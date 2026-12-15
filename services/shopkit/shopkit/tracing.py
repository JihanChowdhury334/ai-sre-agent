"""Optional OpenTelemetry tracing: one trace per customer request, across every service it touches.

Off unless OTEL_EXPORTER_OTLP_ENDPOINT is set (e.g. http://jaeger:4318 in docker compose), so the evals and
tests run exactly as before. When on, each service exports spans for:
  - every incoming HTTP request (FastAPI), except /health and /metrics scrapes,
  - every call it makes to another service (httpx), which also passes the trace context along in the
    traceparent header, so users and payments join the trace that orders started,
  - every database query (psycopg).
Log lines written inside a traced request carry its trace_id, so a log line can be looked up in Jaeger.
"""
from __future__ import annotations

import os

from fastapi import FastAPI

try:
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
except ImportError:  # tracing packages are optional
    trace = None

_instrumented_clients = False


def enabled() -> bool:
    return trace is not None and bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"))


def setup_tracing(service: str, version: str, exporter: SpanExporter | None = None) -> bool:
    """Install the tracer provider and instrument outgoing calls. Call before the DB pool and HTTP clients exist.

    exporter: tests pass an in-memory exporter; otherwise OTLP over HTTP to OTEL_EXPORTER_OTLP_ENDPOINT.
    Returns whether tracing is on.
    """
    global _instrumented_clients
    if trace is None or (exporter is None and not enabled()):
        return False
    if exporter is None:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        exporter = OTLPSpanExporter()  # reads OTEL_EXPORTER_OTLP_ENDPOINT
    provider = TracerProvider(resource=Resource.create({"service.name": service, "service.version": version}))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    if not _instrumented_clients:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
        HTTPXClientInstrumentor().instrument()
        PsycopgInstrumentor().instrument(enable_commenter=False)
        _instrumented_clients = True
    return True


def instrument_app(app: FastAPI) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,metrics")


def current_trace_id() -> str | None:
    """The 32-hex-digit id of the trace this code runs in, or None outside a traced request."""
    if trace is None:
        return None
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None
