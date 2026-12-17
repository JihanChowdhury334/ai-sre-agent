"""OpenTelemetry tracing in shopkit: one trace across services, and trace ids in the logs (no database needed)."""
import json
import logging
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "shopkit"))
pytest.importorskip("opentelemetry.sdk")
from fastapi import FastAPI  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402
from opentelemetry.trace import SpanKind  # noqa: E402
from shopkit import tracing  # noqa: E402
from shopkit.logs import JsonFormatter  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve(app: FastAPI, port: int):
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{port}/health", timeout=0.2)
            return server
        except httpx.HTTPError:
            time.sleep(0.05)
    raise RuntimeError("test server did not start")


def test_tracing_is_off_without_an_endpoint(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert tracing.enabled() is False
    assert tracing.setup_tracing("users", "v1") is False
    assert tracing.current_trace_id() is None


def test_one_trace_across_two_services_and_ids_in_logs():
    exporter = InMemorySpanExporter()
    assert tracing.setup_tracing("front", "v1", exporter=exporter)
    back_port, front_port = free_port(), free_port()
    lines = []
    logger = logging.getLogger("tracing-test")
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(JsonFormatter("back").format(record))
    logger.addHandler(handler)

    back = FastAPI()

    @back.get("/health")
    def back_health():
        return {"ok": True}

    @back.get("/work")
    def work():
        logger.error("something failed here")
        return {"done": True}

    front = FastAPI()

    @front.get("/health")
    def front_health():
        return {"ok": True}

    @front.get("/order")
    def order():
        with httpx.Client() as client:  # created after setup_tracing, like the services' clients
            return client.get(f"http://127.0.0.1:{back_port}/work").json()

    tracing.instrument_app(back)
    tracing.instrument_app(front)
    servers = [serve(back, back_port), serve(front, front_port)]
    try:
        assert httpx.get(f"http://127.0.0.1:{front_port}/order").json() == {"done": True}
        time.sleep(0.2)
        from opentelemetry import trace
        trace.get_tracer_provider().force_flush()
    finally:
        for s in servers:
            s.should_exit = True

    spans = exporter.get_finished_spans()
    servers_spans = [s for s in spans if s.kind == SpanKind.SERVER]
    client_spans = [s for s in spans if s.kind == SpanKind.CLIENT]
    order_span = next(s for s in servers_spans if "/order" in s.name)
    work_span = next(s for s in servers_spans if "/work" in s.name)
    call_span = next(s for s in client_spans if s.attributes.get("url.full", s.attributes.get("http.url", "")).endswith("/work"))

    # The request into front and the request into back are one trace, linked through front's outgoing call.
    trace_id = order_span.context.trace_id
    assert work_span.context.trace_id == trace_id == call_span.context.trace_id
    assert call_span.parent.span_id == order_span.context.span_id
    assert work_span.parent.span_id == call_span.context.span_id
    # Health checks are not traced (they would drown the real traffic).
    assert not any("/health" in s.name for s in spans)
    # A log line written while handling the request carries the trace id, so it can be found in Jaeger.
    logged = [json.loads(line) for line in lines]
    assert logged and logged[0]["trace_id"] == format(trace_id, "032x")
