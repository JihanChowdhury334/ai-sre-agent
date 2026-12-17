"""FastAPI app factory shared by every shop service: metrics, logging, chaos and admin endpoints."""
import json
import logging
import random
import time
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    Info,
    PlatformCollector,
    ProcessCollector,
    generate_latest,
)

from .chaos import ChaosState, DeployLog
from .config import Settings
from .db import Database
from .logs import log, setup_logging
from .tracing import instrument_app, setup_tracing

BAD_VERSION = "v1.5.0"


class Service:
    """Everything a service handler needs: settings, db, logger, metrics, chaos."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.logger = setup_logging(settings.service, settings.log_dir)
        self.chaos = ChaosState()
        self.deploys = DeployLog(stable_version=settings.version)
        self.registry = CollectorRegistry()
        ProcessCollector(registry=self.registry)
        PlatformCollector(registry=self.registry)
        self.requests = Counter("http_requests_total", "HTTP requests", ["route", "method", "status"], registry=self.registry)
        self.latency = Histogram(
            "http_request_duration_seconds", "Request latency", ["route"], registry=self.registry,
            buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5),
        )
        self.downstream = Counter("downstream_requests_total", "Calls to other services", ["target", "outcome"], registry=self.registry)
        self.info = Info("app", "Build info", registry=self.registry)
        self.info.info({"version": self.deploys.current, "service": settings.service})
        self.db = Database(settings.db_dsn, settings.db_pool_max, settings.db_pool_timeout, self.chaos, self.logger)
        db_latency = Histogram(
            "db_query_duration_seconds", "Database query time once a connection is checked out", registry=self.registry,
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.15, 0.25, 0.5, 1.0, 2.5),
        )
        self.db.observe = db_latency.observe
        Gauge("db_pool_in_use", "Connections checked out", registry=self.registry).set_function(self.db.in_use)
        Gauge("db_pool_max", "Pool size limit", registry=self.registry).set_function(lambda: self.db.max_size)
        Gauge("db_pool_waiting", "Requests waiting for a connection", registry=self.registry).set_function(self.db.waiting)
        self.load_state()

    def set_version(self, version: str) -> None:
        self.info.info({"version": version, "service": self.settings.service})

    # ---- state that survives a restart: what is deployed (and, for a bad release, the bad code itself).
    # Runtime faults (leaks, CPU hog, outage) live only in the process, so a real restart clears them.
    def _state_path(self) -> Path | None:
        return Path(self.settings.state_dir) / f"{self.settings.service}.json" if self.settings.state_dir else None

    def save_state(self) -> None:
        path = self._state_path()
        if path is None:
            return
        bad = self.chaos.is_("bad_deploy")
        state = {"history": self.deploys.history, "bad_deploy": self.chaos.params if bad else None}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(path)

    def load_state(self) -> None:
        path = self._state_path()
        if path is None or not path.exists():
            return
        state = json.loads(path.read_text())
        self.deploys.history = state["history"]
        self.set_version(self.deploys.current)
        if state.get("bad_deploy") is not None:
            self.chaos.set("bad_deploy", state["bad_deploy"])


def _route_label(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", request.url.path)


def create_app(settings: Settings, register: Callable[[FastAPI, Service], None]) -> FastAPI:
    tracing = setup_tracing(settings.service, settings.version)  # before the DB pool and HTTP clients exist
    svc = Service(settings)
    app = FastAPI(title=f"{settings.service} service")
    app.state.svc = svc
    if tracing:
        instrument_app(app)

    def check_admin(token: str | None) -> None:
        if token != settings.admin_token:
            raise HTTPException(status_code=401, detail="bad admin token")

    def check_ops(token: str | None) -> None:
        if token not in (settings.admin_token, settings.ops_token):
            raise HTTPException(status_code=401, detail="bad ops token")

    @app.middleware("http")
    async def observe(request: Request, call_next):
        path = request.url.path
        if path.startswith("/admin"):
            return await call_next(request)
        if svc.chaos.is_("unavailable"):
            # Simulates a dead process: nothing answers, including health and metrics.
            return JSONResponse({"detail": "service unavailable"}, status_code=503)
        if path == "/metrics":
            return await call_next(request)

        start = time.perf_counter()
        status = 500
        try:
            if svc.chaos.is_("bad_deploy") and path != "/health" and random.random() < svc.chaos.param("error_rate", 0.45):
                log(svc.logger, logging.ERROR, "unhandled exception in request handler",
                    path=path, version=svc.deploys.current,
                    error=svc.chaos.param("error", "KeyError: 'currency' in serialize_response()"))
                response = JSONResponse({"detail": "internal error"}, status_code=500)
            else:
                response = await call_next(request)
            status = response.status_code
            return response
        except Exception as exc:  # noqa: BLE001 - every failure becomes a logged 500
            log(svc.logger, logging.ERROR, "request failed", path=path, error=f"{type(exc).__name__}: {exc}")
            return JSONResponse({"detail": "internal error"}, status_code=500)
        finally:
            route = _route_label(request)
            svc.latency.labels(route).observe(time.perf_counter() - start)
            svc.requests.labels(route, request.method, str(status)).inc()

    # async: served on the event loop, so a saturated worker pool cannot starve health checks or scrapes
    @app.get("/health")
    async def health():
        return {"status": "ok", "service": settings.service, "version": svc.deploys.current}

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(svc.registry), media_type=CONTENT_TYPE_LATEST)

    # ---- admin: used by the eval runner (chaos) and by approved remediations (restart / rollback) ----
    # async (event loop, not the worker pool): they never block, and must answer even when workers are saturated

    @app.get("/admin/info")
    async def admin_info():
        return {"service": settings.service, "version": svc.deploys.current, "deploys": svc.deploys.history[-5:]}

    @app.get("/admin/chaos")
    async def get_chaos(x_admin_token: str | None = Header(default=None)):
        check_admin(x_admin_token)
        return {"fault": svc.chaos.fault, "params": svc.chaos.params}

    @app.post("/admin/chaos")
    async def set_chaos(body: dict, x_admin_token: str | None = Header(default=None)):
        check_admin(x_admin_token)
        fault = body.get("fault")
        try:
            svc.chaos.set(fault, body.get("params"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if fault == "bad_deploy":
            version = svc.chaos.param("version", BAD_VERSION)
            svc.deploys.deploy(version, note=svc.chaos.param("note", f"release {version.lstrip('v')}"))
            svc.set_version(version)
            log(svc.logger, logging.INFO, "deployed new version", version=version)
        if fault == "unavailable":
            log(svc.logger, logging.CRITICAL, "worker process exited unexpectedly", signal="SIGKILL", exit_code=137)
        svc.save_state()
        return {"ok": True, "fault": fault}

    @app.post("/admin/deploy")
    async def deploy(body: dict, x_admin_token: str | None = Header(default=None)):
        """A harmless deploy, used by scenarios as a red herring."""
        check_admin(x_admin_token)
        version = body.get("version", "v1.4.3")
        svc.deploys.deploy(version, note=body.get("note", "config change"))
        svc.set_version(version)
        log(svc.logger, logging.INFO, "deployed new version", version=version)
        svc.save_state()
        return {"ok": True, "version": version}

    @app.post("/admin/restart")
    async def restart(x_admin_token: str | None = Header(default=None)):
        """Simulated restart: frees leaked memory and connections. Does NOT undo a bad deploy."""
        check_ops(x_admin_token)
        if svc.chaos.fault != "bad_deploy":
            svc.chaos.clear()  # stop the fault first, so in-flight requests can't re-leak what we free
        released = svc.db.release_leaked()
        svc.chaos.free_memory()
        log(svc.logger, logging.WARNING, "service restarted", released_connections=released)
        return {"ok": True, "released_connections": released}

    @app.post("/admin/rollback")
    async def rollback(x_admin_token: str | None = Header(default=None)):
        check_ops(x_admin_token)
        previous = svc.deploys.rollback()
        if previous is None:
            raise HTTPException(status_code=409, detail="nothing to roll back to")
        if svc.chaos.is_("bad_deploy"):
            svc.chaos.clear()
        svc.set_version(previous)
        log(svc.logger, logging.WARNING, "rolled back deploy", version=previous)
        svc.save_state()
        return {"ok": True, "version": previous}

    @app.post("/admin/reset")
    async def reset(x_admin_token: str | None = Header(default=None)):
        """Full reset between eval scenarios: clear every fault and restore the stable version."""
        check_admin(x_admin_token)
        svc.chaos.clear()
        svc.db.release_leaked()
        svc.chaos.free_memory()
        if svc.deploys.current != settings.version:
            svc.deploys.deploy(settings.version, note="reset to stable")
            svc.set_version(settings.version)
        svc.save_state()
        return {"ok": True}

    register(app, svc)
    return app


def chaos_tick(svc: Service) -> None:
    """Per-request side effects for faults that live in the request path."""
    if svc.chaos.is_("memory_leak"):
        svc.chaos.leak_memory()
    elif svc.chaos.is_("cpu_hog"):
        svc.chaos.burn_cpu()
