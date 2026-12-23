"""The incident API: open an investigation, read what the agent found, approve or reject its fix.

    APPROVER_TOKEN=... uvicorn sre_agent.api:app --app-dir agent --port 8300     # docs at /docs

    POST /api/incidents                  an alert comes in; the agent investigates in the background
    GET  /api/incidents, /api/incidents/{id}
    POST /api/incidents/{id}/decision    a person approves or rejects the proposed fix
    GET  /api/services                   live health, metrics and what the evidence gate sees

Reading is open; opening an incident or deciding on a fix needs the X-Approver-Token header. The agent never
approves its own fix: it only leaves a proposal. An approval can come long after the investigation, so the
evidence gate reads the telemetry again before anything runs, and a fix that is no longer supported is not run.

The dashboard (dashboard/, built with npm run build) is served at / when it has been built.
"""
from __future__ import annotations

import hmac
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Callable, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import evidence, telemetry
from .config import ROOT, SERVICES, AgentConfig, load_dotenv
from .incident import verify_recovery
from .store import Store
from .tools import PENDING, Incident, Toolbox, Trace, execute_remediation

Status = Literal["investigating", "awaiting_approval", "applying", "resolved", "not_recovered", "escalated",
                 "rejected", "outdated", "no_fault", "needs_review", "failed"]
Investigate = Callable[[Incident], Trace]


class NewIncident(BaseModel):
    alert: str = Field(min_length=3, max_length=300, examples=["orders: checkout failures above 5%"])
    agent: Literal["baseline", "llm"] = "baseline"


class Decision(BaseModel):
    approve: bool
    by: str = Field(min_length=1, max_length=80, description="who decided, for the record")


class IncidentSummary(BaseModel):
    id: str
    alert: str
    agent: str
    status: Status
    created_at: float
    updated_at: float
    outcome: str | None = None
    diagnosis: dict | None = None


class IncidentDetail(IncidentSummary):
    proposal: dict | None = None
    decided_by: str | None = None
    result: dict | None = None
    evidence_checks: list[dict] = []
    steps: list[dict] = []
    timeline: list[dict] = []
    usage: dict | None = None


def investigators(cfg: AgentConfig) -> dict[str, Investigate]:
    def baseline(inc: Incident) -> Trace:
        from .baseline import run_baseline
        return run_baseline(inc, cfg, lambda _p: PENDING)

    def llm(inc: Incident) -> Trace:
        from .agent import run_llm_agent
        from .llm import make_provider
        return run_llm_agent(make_provider(None), inc, cfg, lambda _p: PENDING)
    return {"baseline": baseline, "llm": llm}


class Desk:
    """Runs investigations and approved fixes, and keeps their state in the store."""

    def __init__(self, cfg: AgentConfig, store: Store, agents: dict[str, Investigate], window_s: float = 120,
                 make_metrics=telemetry.make_metrics, verify_timeout: float = 60):
        self.cfg, self.store, self.agents, self.window_s = cfg, store, agents, window_s
        self.make_metrics, self.verify_timeout = make_metrics, verify_timeout
        self.pool = ThreadPoolExecutor(2, thread_name_prefix="incident")
        self.live, self.live_lock = make_metrics(cfg), threading.Lock()

    def open(self, new: NewIncident) -> tuple[dict, bool]:
        incident, created = self.store.create(new.alert, new.agent)
        if created:
            self.pool.submit(self._guard, self._investigate, incident, "investigating")
        return incident, created

    def approve(self, incident: dict) -> None:
        self.pool.submit(self._guard, self._apply, incident, "applying")

    def _guard(self, work, incident: dict, status: str) -> None:
        """A crash in a worker must end up on the incident, not vanish with the thread."""
        try:
            work(incident)
        except Exception as exc:  # noqa: BLE001
            self.store.claim(incident["id"], status, "failed", outcome=f"{type(exc).__name__}: {exc}")

    def _investigate(self, incident: dict) -> None:
        window_start = incident["created_at"] - self.window_s
        trace = self.agents[incident["agent"]](Incident(incident["id"], incident["alert"], window_start))
        t = trace.to_dict()
        proposal = next((r for r in t["remediations"] if r.get("approved") is None), None)
        d = t["diagnosis"] or {}
        if proposal:
            status, outcome = "awaiting_approval", None
        elif t["error"]:
            status, outcome = "failed", t["error"]
        elif d.get("disputed_by"):
            status, outcome = "needs_review", f"the agent found nothing, but the telemetry shows: {d['disputed_by']}"
        elif d.get("fault_type") == "none":
            status, outcome = "no_fault", "every reading is within its normal range"
        else:
            status, outcome = "needs_review", "the agent named a fault but proposed no fix that the telemetry supports"
        self.store.claim(incident["id"], "investigating", status, outcome=outcome, diagnosis=t["diagnosis"], proposal=proposal,
                         evidence_checks=t["evidence_checks"], steps=t["steps"], timeline=t["timeline"], usage=t["usage"])

    def _apply(self, incident: dict) -> None:
        p, end = incident["proposal"], lambda status, **data: self.store.claim(incident["id"], "applying", status, **data)
        if p["action"] == "escalate":
            end("escalated", outcome="handed to a person", result=execute_remediation(self.cfg, p["service"], p["action"]))
            return
        metrics = self.make_metrics(self.cfg)
        inc = Incident(incident["id"], incident["alert"], incident["created_at"] - self.window_s)
        box = Toolbox(self.cfg, inc, Trace(inc, "approval"), metrics=metrics)
        ok, found = box.check(f"{p['action']} {p['service']}", lambda f: evidence.supports_action(f, p["service"], p["action"]))
        checks = incident["evidence_checks"] + box.trace.evidence_checks
        if not ok:
            end("outdated", evidence_checks=checks,
                outcome=f"not run: the telemetry no longer supports it. It now shows: {evidence.describe(found)}")
            return
        result = execute_remediation(self.cfg, p["service"], p["action"])
        if not result["ok"]:
            end("failed", result=result, evidence_checks=checks, outcome="the fix did not run successfully")
            return
        healthy, _ = verify_recovery(self.cfg, p["service"], self.verify_timeout, self.make_metrics(self.cfg))
        end("resolved" if healthy else "not_recovered", result=result, evidence_checks=checks,
            outcome="service healthy after the fix" if healthy else "the fix ran but the service still looks unhealthy")

    def services(self) -> dict:
        with self.live_lock:  # the scraper keeps history between calls and is not safe to share
            now = time.time()
            box = Toolbox(self.cfg, Incident("live", "", now - self.window_s), Trace(None, "live"), metrics=self.live)
            found = box.observe()
            out = {}
            for s in SERVICES:
                try:
                    metrics = self.live.summary(s)
                except Exception as exc:  # noqa: BLE001 - show the outage instead of failing the page
                    metrics = {"error": f"{type(exc).__name__}: {exc}"}
                out[s] = {"health": telemetry.health(self.cfg, s), "metrics": metrics,
                          "signals": [x.to_dict() for x in found if x.service == s]}
        return {"at": now, "services": out, "database": [x.to_dict() for x in found if x.service == "postgres"]}


def create_app(desk: Desk, approver_token: str | None, dashboard: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        desk.store.close_interrupted()
        yield
        desk.pool.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="AI SRE agent", version="1.0.0", lifespan=lifespan,
                  description="Open an incident, read the agent's findings, approve or reject its fix.")

    def approver(x_approver_token: str | None = Header(default=None)) -> None:
        if not approver_token:
            raise HTTPException(503, "APPROVER_TOKEN is not set, so nobody can open incidents or approve fixes")
        if not hmac.compare_digest((x_approver_token or "").encode(), approver_token.encode()):
            raise HTTPException(401, "missing or wrong X-Approver-Token")

    def find(incident_id: str) -> dict:
        incident = desk.store.get(incident_id)
        if incident is None:
            raise HTTPException(404, "no such incident")
        return incident

    @app.post("/api/incidents", status_code=202, response_model=IncidentSummary, dependencies=[Depends(approver)],
              responses={200: {"description": "This alert already has an open incident, which is returned."}})
    def open_incident(new: NewIncident, response: Response):
        """Start an investigation. Returns at once; poll the incident for progress."""
        incident, created = desk.open(new)
        if not created:
            response.status_code = 200
        return incident

    @app.get("/api/incidents", response_model=list[IncidentSummary])
    def list_incidents(limit: int = Query(default=50, ge=1, le=200)):
        """Newest first."""
        return desk.store.list(limit)

    @app.get("/api/incidents/{incident_id}", response_model=IncidentDetail)
    def get_incident(incident_id: str):
        """Everything the agent looked at, what the evidence gate said, and the proposed fix."""
        return find(incident_id)

    @app.post("/api/incidents/{incident_id}/decision", response_model=IncidentDetail, dependencies=[Depends(approver)],
              responses={409: {"description": "Nothing is waiting for a decision (already decided, or no fix proposed)."}})
    def decide(incident_id: str, decision: Decision):
        """Approve or reject the proposed fix. Only the first decision counts."""
        incident = find(incident_id)
        status = "applying" if decision.approve else "rejected"
        extra = {} if decision.approve else {"outcome": "rejected; nothing was changed"}
        if not desk.store.claim(incident_id, "awaiting_approval", status, decided_by=decision.by, **extra):
            raise HTTPException(409, f"nothing to decide: this incident is {find(incident_id)['status']}")
        if decision.approve:
            desk.approve(incident)
        return find(incident_id)

    @app.get("/api/services")
    def services():
        """Live view of the shop. Takes a few seconds without Prometheus, because rates need two samples."""
        return desk.services()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    if dashboard and os.path.isdir(dashboard):
        app.mount("/", StaticFiles(directory=dashboard, html=True), name="dashboard")
    return app


def build() -> FastAPI:
    load_dotenv()
    cfg = AgentConfig()
    store = Store(os.getenv("INCIDENT_DB", str(ROOT / "data" / "incidents.db")))
    return create_app(Desk(cfg, store, investigators(cfg)), os.getenv("APPROVER_TOKEN"),
                      os.getenv("DASHBOARD_DIR", str(ROOT / "dashboard" / "dist")))


def __getattr__(name: str):
    """`uvicorn sre_agent.api:app` builds the app; importing this module for tests does not."""
    if name == "app":
        return build()
    raise AttributeError(name)
