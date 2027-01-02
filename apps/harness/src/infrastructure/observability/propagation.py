from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import httpx2
from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from src.infrastructure.observability.tracing import get_tracer


def trace_requests(app: FastAPI) -> None:
    """Makes a span of each request to app but health checks, in its caller's trace"""
    FastAPIInstrumentor.instrument_app(
        app, excluded_urls="/health$", exclude_spans=["receive", "send"]
    )


def traced_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | float | None = None,
    auth: httpx2.Auth | None = None,
    follow_redirects: bool = False,
) -> httpx2.AsyncClient:
    """A client for calls to Zumi's own services, which join the current trace"""
    client = httpx2.AsyncClient(
        headers=headers, timeout=timeout, auth=auth, follow_redirects=follow_redirects
    )
    HTTPX2ClientInstrumentor.instrument_client(client)
    return client


def get_traceparent() -> str | None:
    """The current trace as a W3C traceparent header, none outside a trace"""
    headers: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(headers)
    return headers.get("traceparent")


@contextmanager
def run_span(agent: str, run_id: UUID, traceparent: str | None) -> Iterator[None]:
    """A span of one run, in the trace that traceparent names or else in a new one"""
    headers = {} if traceparent is None else {"traceparent": traceparent}
    with get_tracer(__name__).start_as_current_span(
        f"run {agent}",
        context=TraceContextTextMapPropagator().extract(headers),
        attributes={"agent": agent, "run_id": str(run_id)},
    ):
        yield
