"""Structured logging, tracing and metrics. Nothing sensitive is ever written: log events and span
attributes pass through the redactor, and request/response bodies are never logged."""

from __future__ import annotations

import contextlib
import logging
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import structlog
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from .config import get_settings
from .redaction import redact, redact_text

correlation_var: ContextVar[str] = ContextVar("correlation_id", default="-")
# set while a session with history disabled is handling candidate speech/text: suppresses content logging
no_content_var: ContextVar[bool] = ContextVar("no_content", default=False)

REGISTRY = CollectorRegistry()
HTTP_REQUESTS = Counter("cp_http_requests_total", "HTTP requests", ["method", "route", "status"], registry=REGISTRY)
HTTP_LATENCY = Histogram("cp_http_request_seconds", "HTTP request latency", ["method", "route"], registry=REGISTRY,
                         buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 15))
AGENT_RUNS = Counter("cp_agent_runs_total", "Agent runs", ["agent", "status", "engine"], registry=REGISTRY)
PROVIDER_CALLS = Counter("cp_provider_calls_total", "Model gateway calls", ["provider", "operation", "status"],
                         registry=REGISTRY)
PROVIDER_LATENCY = Histogram("cp_provider_call_seconds", "Model gateway latency", ["provider", "operation"],
                             registry=REGISTRY, buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60))
EXTERNAL_ACTIONS = Counter("cp_external_actions_total", "External actions", ["kind", "outcome"], registry=REGISTRY)
POLICY_BLOCKS = Counter("cp_policy_blocks_total", "Actions refused by policy", ["reason"], registry=REGISTRY)
OUTBOX_PENDING = Gauge("cp_outbox_pending", "Pending outbox events", registry=REGISTRY)
ANSWER_LATENCY = Histogram("cp_answer_stage_seconds", "Interview answer latency by stage", ["stage"],
                           registry=REGISTRY, buckets=(0.05, 0.1, 0.25, 0.5, 1, 1.5, 2, 4, 8, 15))
WORKFLOW_RUNS = Counter("cp_workflow_runs_total", "Workflow runs", ["kind", "status"], registry=REGISTRY)

_configured = False


def _redact_processor(_logger: Any, _name: str, event: dict[str, Any]) -> dict[str, Any]:
    keep = {k: event.pop(k) for k in ("timestamp", "level", "event", "correlation_id", "logger") if k in event}
    clean = redact(event, pii=True)
    if isinstance(keep.get("event"), str):
        keep["event"] = redact_text(keep["event"], pii=True, limit=500)
    return {**keep, **clean}


def _correlation(_logger: Any, _name: str, event: dict[str, Any]) -> dict[str, Any]:
    event.setdefault("correlation_id", correlation_var.get())
    return event


class _Stdout:
    """Writes to whatever ``sys.stdout`` is at the time of the write. Logging is configured once, early; binding it to
    the stream object of that moment would bypass any later redirection (a supervisor, a test capture)."""

    def write(self, text: str) -> int:
        return sys.stdout.write(text)

    def flush(self) -> None:
        sys.stdout.flush()


def configure(service: str = "careerpilot-api") -> None:
    global _configured
    if _configured:
        return
    s = get_settings()
    level = getattr(logging, s.log_level.upper(), logging.INFO)
    logging.basicConfig(stream=_Stdout(), level=level, format="%(message)s")
    for noisy in ("uvicorn.access", "httpx", "httpcore", "sqlalchemy.engine", "temporalio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _correlation,
            _redact_processor,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(_Stdout()),
        cache_logger_on_first_use=True,
    )
    provider = TracerProvider(resource=Resource.create({"service.name": service, "deployment.environment": s.env}))
    if s.otel_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=s.otel_endpoint.rstrip("/") + "/v1/traces")))
    with contextlib.suppress(Exception):  # the provider may already be set (tests, reloads)
        trace.set_tracer_provider(provider)
    _configured = True


log = structlog.get_logger("careerpilot")
tracer = trace.get_tracer("careerpilot")


@contextmanager
def span(name: str, **attrs: Any):
    """Trace span whose attributes are redacted. Content attributes are dropped while ``no_content`` is set."""
    with tracer.start_as_current_span(name) as sp:
        safe = redact(attrs, pii=True)
        for k, v in safe.items():
            if no_content_var.get() and k in ("text", "question", "answer", "transcript", "content"):
                continue
            sp.set_attribute(k, v if isinstance(v, (str, int, float, bool)) else str(v))
        sp.set_attribute("correlation_id", correlation_var.get())
        t0 = time.perf_counter()
        try:
            yield sp
        finally:
            sp.set_attribute("duration_ms", round((time.perf_counter() - t0) * 1000, 2))
