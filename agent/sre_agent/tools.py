"""The agent's tools: one definition, used by both the LLM agent and the rule-based baseline.

Each call is recorded in the trace. Remediations go through an approval gate before anything changes.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Callable

import httpx

from . import evidence, history, telemetry
from .config import ACTIONS, FAULT_TYPES, SERVICES, AgentConfig

ROOT_CAUSE_TARGETS = SERVICES + ["postgres", "none"]

TOOL_SPECS = [
    {
        "name": "list_services",
        "description": "List every component with its health check result, running version and dependencies. Start here.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_service_metrics",
        "description": (
            "Current golden signals for one service, measured over the last few seconds: requests/s, 5xx error rate, "
            "p50/p95 latency, CPU cores used, memory RSS and its growth, DB connection pool usage, and the rate and error "
            "rate of its calls to downstream services. Healthy reference ranges for this shop: p95 < 100 ms, "
            "CPU about 0.02-0.10 cores at normal load (0.2+ in one service while the others idle is a CPU problem, "
            "even if its latency has dropped back under the alert threshold), RSS < 150 MB and flat (growth under ~25 MB/min; memory_growth_window_s says how many "
            "seconds the growth trend covers), pool in_use well below max, error rate ~0. A few MB of growth while "
            "requests queue (full pool, slow database) is buffering, not a leak. "
            "If the scrape fails, the service is not answering."
        ),
        "parameters": {
            "type": "object",
            "properties": {"service": {"type": "string", "enum": SERVICES}},
            "required": ["service"],
        },
    },
    {
        "name": "get_error_logs",
        "description": "WARNING/ERROR/CRITICAL log lines for one service since the alert window opened, grouped with counts.",
        "parameters": {
            "type": "object",
            "properties": {"service": {"type": "string", "enum": SERVICES}},
            "required": ["service"],
        },
    },
    {
        "name": "get_dependency_graph",
        "description": "Which services call which. Errors in a caller can be caused by a failing dependency.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_recent_deploys",
        "description": "Deploys during the alert window, per service (omit service for all). A deploy right before errors started is suspicious; an unrelated deploy is not.",
        "parameters": {
            "type": "object",
            "properties": {"service": {"type": "string", "enum": SERVICES}},
            "required": [],
        },
    },
    {
        "name": "propose_remediation",
        "description": (
            "Propose ONE remediation. A human must approve it before it runs. "
            "restart: clears process state (leaked memory, leaked DB connections, CPU-bound runaway work, crashed process); "
            "it does NOT undo a bad release. rollback: reverts the service to its previous version. "
            "escalate: page a human (use for problems outside the services, e.g. the database itself)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "enum": SERVICES + ["postgres"]},
                "action": {"type": "string", "enum": ["restart", "rollback", "escalate"]},
                "reason": {"type": "string"},
            },
            "required": ["service", "action", "reason"],
        },
    },
    {
        "name": "submit_diagnosis",
        "description": "Finish the investigation. Call exactly once, after any remediation.",
        "parameters": {
            "type": "object",
            "properties": {
                "root_cause_service": {"type": "string", "enum": ROOT_CAUSE_TARGETS},
                "fault_type": {"type": "string", "enum": FAULT_TYPES},
                "summary": {"type": "string", "description": "2-4 sentences: the evidence chain from symptom to cause."},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            },
            "required": ["root_cause_service", "fault_type", "summary", "confidence"],
        },
    },
]

# Offered only when AgentConfig.past_incidents is on.
HISTORY_SPEC = {
    "name": "find_similar_incidents",
    "description": (
        "Up to three past incidents whose readings looked most like what you have read so far, with their confirmed "
        "cause and fix. Read the metrics of every service first: the search uses what you found, so it needs no "
        "arguments. A past incident is a hint, not evidence: check that its cause fits the readings you have now."
    ),
    "parameters": {"type": "object", "properties": {}, "required": []},
}


@dataclass
class Incident:
    id: str
    alert: str
    window_start: float  # when the alert window opened; logs and deploys are read from here on


@dataclass
class Proposal:
    service: str
    action: str
    reason: str


Approver = Callable[[Proposal], "bool | str"]
PENDING = "pending"  # an approver may return this: the fix waits for a human outside the agent loop


def auto_approve(_: Proposal) -> bool:
    return True


def ask_human(p: Proposal) -> bool:
    print(f"\n>>> Agent proposes: {p.action.upper()} {p.service}\n    reason: {p.reason}")
    return input("    approve? [y/N] ").strip().lower() in ("y", "yes")


@dataclass
class Trace:
    incident: Incident
    agent: str
    model: str | None = None
    started: float = field(default_factory=time.time)
    steps: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "llm_calls": 0})
    remediations: list = field(default_factory=list)
    evidence_checks: list = field(default_factory=list)  # what the evidence gate was asked, and what it saw
    diagnosis: dict | None = None
    finished: float | None = None
    error: str | None = None

    def elapsed(self) -> float:
        return round(time.time() - self.started, 2)

    def timeline(self) -> list[dict]:
        """When each stage happened, in seconds from the alert window opening (the closest thing to 'detected')."""
        base = self.incident.window_start
        off = round(self.started - base, 1)
        events = [{"stage": "detected", "t": 0.0, "detail": self.incident.alert},
                  {"stage": "investigation started", "t": off, "detail": self.agent}]
        if self.steps:
            events.append({"stage": "first evidence gathered", "t": round(off + self.steps[0]["t"], 1),
                           "detail": self.steps[0]["tool"]})
        for r in self.remediations:
            what = f"{r['action']} {r['service']}"
            if "t" in r:
                events.append({"stage": "fix proposed", "t": round(off + r["t"], 1), "detail": what})
            if r.get("approved") and "t" in r:
                events.append({"stage": "fix applied", "t": round(off + r["t"], 1), "detail": what})
        if self.diagnosis and "t" in self.diagnosis:
            d = self.diagnosis
            events.append({"stage": "root cause identified", "t": round(off + d["t"], 1),
                           "detail": f"{d['root_cause_service']}/{d['fault_type']}"})
        return sorted(events, key=lambda e: e["t"])

    def to_dict(self) -> dict:
        return {
            "incident": vars(self.incident), "agent": self.agent, "model": self.model,
            "duration_s": round((self.finished or time.time()) - self.started, 2),
            "tool_calls": len(self.steps), "usage": self.usage, "diagnosis": self.diagnosis,
            "remediations": self.remediations, "evidence_checks": self.evidence_checks, "error": self.error, "notes": self.notes,
            "timeline": self.timeline(), "steps": self.steps,
        }


class Toolbox:
    def __init__(self, cfg: AgentConfig, incident: Incident, trace: Trace, approver: Approver = auto_approve, metrics=None):
        self.cfg = cfg
        self.incident = incident
        self.trace = trace
        self.approver = approver
        self.metrics = metrics or telemetry.make_metrics(cfg)
        self.specs = TOOL_SPECS + ([HISTORY_SPEC] if cfg.past_incidents else [])
        self.done = False
        # Send back, once, a diagnosis of a real fault that skipped propose_remediation, and, once, a "nothing is
        # wrong" that the telemetry contradicts (agents that cannot reconsider turn this off). The LLM sometimes
        # found the right cause and then stopped without acting (or escalating). The baseline never does.
        self.require_remediation = True
        self._reminded = False
        self._doubted = False
        self._left_open_asked = False

    # ---- evidence gate
    def observe(self) -> list[evidence.Signal]:
        """Read every service now, without the model, and say which faults the readings support.
        A source that cannot be read counts as no evidence, so an unverifiable fix is refused."""
        readings = evidence.empty()
        for s, r in readings.items():
            r.health = _try(telemetry.health, self.cfg, s)
            r.metrics = _try(self.metrics.summary, s)
            deploys = _try(telemetry.recent_deploys, self.cfg, self.incident.window_start, s) or {}
            r.deploys = deploys.get(s, {}).get("deploys_in_window")
            r.slow_queries = evidence.slow_query_lines(
                _try(telemetry.read_logs, self.cfg.log_dir, s, self.incident.window_start) or {})
        return evidence.signals(readings, self.cfg.rss_limit_mb)

    def check(self, claim: str, supported: Callable[[list[evidence.Signal]], bool]) -> tuple[bool, list[evidence.Signal]]:
        """Ask the gate about one claim and keep the answer in the trace."""
        found = self.observe()
        ok = supported(found)
        self.trace.evidence_checks.append({"t": self.trace.elapsed(), "claim": claim, "supported": ok,
                                           "signals": [x.to_dict() for x in found]})
        return ok, found

    # ---- tool implementations
    def list_services(self) -> dict:
        out = {s: {**telemetry.health(self.cfg, s), "depends_on": telemetry.DEPENDENCIES[s]} for s in SERVICES}
        out["postgres"] = {"status": "no direct health check; inspect it through the services that use it",
                           "depends_on": []}
        return out

    def get_service_metrics(self, service: str) -> dict:
        return self.metrics.summary(service)

    def get_error_logs(self, service: str) -> dict:
        if service not in SERVICES:
            return {"error": f"unknown service {service!r}"}
        return telemetry.read_logs(self.cfg.log_dir, service, self.incident.window_start)

    def get_dependency_graph(self) -> dict:
        return telemetry.dependency_graph()

    def get_recent_deploys(self, service: str | None = None) -> dict:
        return telemetry.recent_deploys(self.cfg, self.incident.window_start, service)

    def find_similar_incidents(self) -> dict:
        if not any(s["tool"] == "get_service_metrics" for s in self.trace.steps):
            return {"error": "nothing to compare yet: read the metrics of every service first"}
        found = history.findings(self.trace.steps, self.cfg.rss_limit_mb)
        return {"similar_incidents": history.History.load().similar(found)}

    def propose_remediation(self, service: str, action: str, reason: str = "") -> dict:
        if action not in ("restart", "rollback", "escalate"):
            return {"error": f"unknown action {action!r}"}
        if any(r.get("approved") is None for r in self.trace.remediations):
            return {"error": "a remediation is already waiting for human approval; finish with submit_diagnosis"}
        if self.cfg.evidence_gate and action != "escalate":
            ok, found = self.check(f"{action} {service}", lambda f: evidence.supports_action(f, service, action))
            if not ok:
                return {"error": f"Refused: no current reading of {service} supports a {action}. The telemetry shows: "
                                 f"{evidence.describe(found)}. Look again and propose a fix the readings support, or "
                                 "escalate to a human if you still believe this one is right."}
        p = Proposal(service, action, reason)
        verdict = self.approver(p)
        record = {"service": service, "action": action, "reason": reason, "t": self.trace.elapsed()}
        if verdict == PENDING:
            record["approved"] = None
            self.trace.remediations.append(record)
            return {**record, "status": "pending_approval",
                    "detail": "Sent to a human for approval in the incident ticket. Do not propose another fix; "
                              "finish with submit_diagnosis."}
        record["approved"] = bool(verdict)
        if verdict:
            record["result"] = execute_remediation(self.cfg, service, action)
        self.trace.remediations.append(record)
        return record

    def submit_diagnosis(self, root_cause_service: str, fault_type: str, summary: str = "", confidence: float = 0.5) -> dict:
        if root_cause_service not in ROOT_CAUSE_TARGETS or fault_type not in FAULT_TYPES:
            return {"error": f"root_cause_service must be one of {ROOT_CAUSE_TARGETS} and fault_type one of {FAULT_TYPES}"}
        if (self.require_remediation and fault_type != "none" and not self.trace.remediations
                and not self._reminded):
            self._reminded = True
            want = ACTION_FOR_FAULT[fault_type]
            return {"error": f"Not submitted: you diagnosed {fault_type} but proposed no remediation. The runbook "
                             f"action for {fault_type} is {want!r}: call propose_remediation first, then "
                             "submit_diagnosis again. If you decided there is no fault, submit fault_type 'none'."}
        disputed = None
        if self.cfg.evidence_gate and fault_type == "none":
            ok, found = self.check("nothing is wrong", lambda f: evidence.supports_diagnosis(f, "none", "none"))
            if not ok and self.require_remediation and not self._doubted:
                self._doubted = True
                return {"error": f"Not submitted: you found no fault, but the telemetry shows: {evidence.describe(found)}. "
                                 "Latency back under the alert threshold does not clear it. Investigate that, or submit "
                                 "'none' again if you can explain it; a human will see the disagreement."}
            disputed = None if ok else evidence.describe(found)
        left_open = None
        if self.cfg.evidence_gate and fault_type != "none":
            # Two independent faults: the LLM fixed the loud one and submitted while a second service still read as
            # broken (dev: every unresolved two-fault run; never in a single-fault run). Ask once, as for "none".
            acted = {r["service"] for r in self.trace.remediations}
            ok, found = self.check("every fault handled", lambda f: not _left_open(f, acted))
            if not ok and self.require_remediation and not self._left_open_asked:
                self._left_open_asked = True
                return {"error": "Not submitted: you have not acted on every service that reads as broken: "
                                 f"{evidence.describe(_left_open(found, acted))}. If that is a second, independent "
                                 "fault, propose its fix too, then submit again. If it is a symptom you can explain, "
                                 "submit again; a human will see it."}
            left_open = None if ok else evidence.describe(_left_open(found, acted))
        self.trace.diagnosis = {"root_cause_service": root_cause_service, "fault_type": fault_type,
                                "summary": summary, "confidence": confidence, "t": self.trace.elapsed()}
        if disputed:
            self.trace.diagnosis["disputed_by"] = disputed
        if left_open:
            self.trace.diagnosis["left_open"] = left_open
        self.done = True
        return {"ok": True}

    # ---- dispatch
    def call(self, name: str, args: dict | None) -> dict:
        args = args or {}
        fn = getattr(self, name, None) if name in {t["name"] for t in self.specs} else None
        t0 = time.time()
        if fn is None:
            result = {"error": f"unknown tool {name!r}"}
        else:
            try:
                result = fn(**args)
            except TypeError as exc:
                result = {"error": f"bad arguments for {name}: {exc}"}
            except Exception as exc:  # noqa: BLE001 - a tool failure is information for the agent, not a crash
                result = {"error": f"{type(exc).__name__}: {exc}"}
        self.trace.steps.append({"n": len(self.trace.steps) + 1, "t": round(t0 - self.trace.started, 2), "tool": name, "args": args,
                                 "ms": round((time.time() - t0) * 1000), "result": result})
        return result


def _left_open(found: list[evidence.Signal], acted: set[str]) -> list[evidence.Signal]:
    """Faults in services nobody acted on. db_slow is left out: it has no automated fix and its own escalation."""
    return [x for x in found if x.service not in acted and x.fault != "db_slow"]


def _try(read: Callable, *args):
    try:
        return read(*args)
    except Exception:  # noqa: BLE001 - one unreadable source must not hide the others
        return None


def execute_remediation(cfg: AgentConfig, service: str, action: str) -> dict:
    """Run an approved fix. The agent's only write access: restart a service, roll back its last deploy, or page."""
    if action == "escalate":
        return {"ok": True, "detail": f"paged on-call for {service}"}
    if service not in SERVICES:
        return {"ok": False, "detail": f"cannot {action} {service}: not a managed service"}
    if action == "restart" and cfg.remediation_backend == "docker":
        return restart_container(cfg, service)
    if action == "restart" and cfg.remediation_backend == "k8s":
        return restart_deployment(cfg, service)
    try:  # rollback is a deploy operation, so it always goes through the service's ops endpoint
        r = httpx.post(f"{cfg.service_urls[service]}/admin/{action}", headers={"x-admin-token": cfg.ops_token}, timeout=10)
        return {"ok": r.status_code == 200, "status": r.status_code, "detail": r.json()}
    except (httpx.HTTPError, ValueError) as exc:
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def restart_container(cfg: AgentConfig, service: str, health_timeout: float = 60) -> dict:
    """Really restart the service's container (fresh process, fresh memory), then wait for its health check."""
    import docker  # only needed for this backend

    client = docker.from_env()
    found = client.containers.list(all=True, filters={"label": [f"com.docker.compose.project={cfg.compose_project}",
                                                                 f"com.docker.compose.service={service}"]})
    if not found:
        return {"ok": False, "detail": f"no container for {service} in compose project {cfg.compose_project}"}
    t0 = time.time()
    for c in found:
        c.restart(timeout=5)
    while time.time() - t0 < health_timeout:
        if telemetry.health(cfg, service).get("status") == "up":
            return {"ok": True, "detail": f"restarted container {found[0].name}; healthy after {time.time() - t0:.1f}s"}
        time.sleep(1)
    return {"ok": False, "detail": f"restarted container {found[0].name} but it is not healthy after {health_timeout:.0f}s"}


def restart_deployment(cfg: AgentConfig, service: str, timeout: float = 180, api=None, poll_s: float = 2.0) -> dict:
    """Kubernetes restart: what `kubectl rollout restart` does. Stamping the pod template with the time makes the
    Deployment replace its pods (fresh process, fresh memory); the image and the deployed-version state stay.
    Done when the new pods are rolled out and ready. Needs get + patch on deployments, nothing else
    (deploy/k8s/agent-rbac.yaml). api: tests pass a fake AppsV1Api."""
    if api is None:
        from kubernetes import client, config  # only needed for this backend
        try:
            config.load_incluster_config()
        except config.ConfigException:
            config.load_kube_config()
        api = client.AppsV1Api()
    ns = cfg.k8s_namespace
    try:
        before = api.read_namespaced_deployment(service, ns).metadata.generation
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        api.patch_namespaced_deployment(service, ns, {"spec": {"template": {"metadata": {
            "annotations": {"kubectl.kubernetes.io/restartedAt": stamp}}}}})
    except Exception as exc:  # noqa: BLE001 - an API refusal is a failed fix, reported to the agent
        return {"ok": False, "detail": f"could not restart deployment {ns}/{service}: {type(exc).__name__}: {exc}"}
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = api.read_namespaced_deployment(service, ns)
        st, want = d.status, d.spec.replicas or 1
        if ((st.observed_generation or 0) > before and (st.updated_replicas or 0) == want
                and (st.ready_replicas or 0) == want and (st.replicas or 0) == want):
            return {"ok": True, "detail": f"rolled out new pods for deployment {ns}/{service}; ready after {time.time() - t0:.1f}s"}
        time.sleep(poll_s)
    return {"ok": False, "detail": f"restarted deployment {ns}/{service} but it is not ready after {timeout:.0f}s"}


def render(result: dict, limit: int = 6000) -> str:
    text = json.dumps(result, default=str)
    return text if len(text) <= limit else text[:limit] + "...(truncated)"


ACTION_FOR_FAULT = {
    "memory_leak": "restart", "cpu_saturation": "restart", "db_connection_leak": "restart",
    "service_down": "restart", "bad_deploy": "rollback", "db_slow": "escalate", "none": "none",
}
assert set(ACTION_FOR_FAULT) == set(FAULT_TYPES) and set(ACTION_FOR_FAULT.values()) <= set(ACTIONS)
