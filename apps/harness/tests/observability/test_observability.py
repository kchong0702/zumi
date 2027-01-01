from typing import TypedDict

import pytest
from langchain_core.messages import ToolMessage
from langgraph.graph import END, START, StateGraph
from opentelemetry import metrics as metrics_api
from opentelemetry import trace as trace_api
from z0_guardrail import AGENT_TRUST, Origin

from src.core.config import ObservabilitySettings
from src.infrastructure import PRIVATE
from src.infrastructure.observability import metrics, tracing
from src.infrastructure.observability.instrumentation import instrument
from src.infrastructure.observability.otlp import build_endpoint, parse_headers
from src.infrastructure.observability.private_answers import without_private_answers

pytestmark = pytest.mark.usefixtures("isolate_env")

ENDPOINT = "http://collector:4318"


@pytest.mark.parametrize(
    ("endpoint", "signal", "expected"),
    [
        ("http://collector:4318", "traces", "http://collector:4318/v1/traces"),
        ("http://collector:4318/", "metrics", "http://collector:4318/v1/metrics"),
        (
            "http://collector:4318/v1/metrics",
            "metrics",
            "http://collector:4318/v1/metrics",
        ),
    ],
)
def test_build_endpoint(endpoint, signal, expected):
    obs = ObservabilitySettings(otlp_endpoint=endpoint)

    assert build_endpoint(obs, signal) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("  ", None),
        ("Authorization=Basic YWJj==", {"Authorization": "Basic YWJj=="}),
        ("X-Org = acme, X-Env=dev,", {"X-Org": "acme", "X-Env": "dev"}),
    ],
)
def test_parse_headers(raw, expected):
    obs = ObservabilitySettings(otlp_headers=raw)

    assert parse_headers(obs) == expected


def test_disabled_signals_keep_noop_providers(
    make_settings, span_exporters, metric_exporters
):
    settings = make_settings()

    tracing.configure_tracing(settings)
    metrics.configure_metrics(settings)

    assert span_exporters == [] and metric_exporters == []
    assert isinstance(trace_api.get_tracer_provider(), trace_api.ProxyTracerProvider)
    assert isinstance(
        metrics_api.get_meter_provider(), metrics_api._internal._ProxyMeterProvider
    )


def test_tracing_exports_spans(make_settings, span_exporters):
    settings = make_settings(
        tracing_enabled=True,
        otlp_endpoint=ENDPOINT,
        otlp_headers="Authorization=Bearer token",
    )
    tracing.configure_tracing(settings)
    tracing.configure_tracing(settings)  # idempotent

    with tracing.get_tracer("test").start_as_current_span("hello"):
        pass
    tracing.shutdown_tracing()

    [exporter] = span_exporters
    assert exporter.kwargs == {
        "endpoint": f"{ENDPOINT}/v1/traces",
        "headers": {"Authorization": "Bearer token"},
    }
    [span] = exporter.spans
    assert span.name == "hello"
    assert span.resource.attributes["service.name"] == "harness"
    assert span.resource.attributes["service.version"] == "0.1.0"
    assert span.resource.attributes["deployment.environment"] == "dev"


def test_metrics_exports_on_shutdown(make_settings, metric_exporters):
    settings = make_settings(metrics_enabled=True, otlp_endpoint=ENDPOINT)
    metrics.configure_metrics(settings)
    metrics.configure_metrics(settings)  # idempotent

    counter = metrics.get_meter("test").create_counter("harness.test.requests")
    counter.add(2)
    counter.add(1)
    metrics.shutdown_metrics()

    [exporter] = metric_exporters
    assert exporter.kwargs == {"endpoint": f"{ENDPOINT}/v1/metrics", "headers": None}
    exported = {
        metric.name: (resource_metrics.resource, metric)
        for batch in exporter.batches
        for resource_metrics in batch.resource_metrics
        for scope_metrics in resource_metrics.scope_metrics
        for metric in scope_metrics.metrics
    }
    resource, metric = exported["harness.test.requests"]
    assert sum(point.value for point in metric.data.data_points) == 3
    assert resource.attributes["service.name"] == "harness"


class _State(TypedDict):
    count: int


def test_langchain_instrumentation_traces_langgraph(make_settings, span_exporters):
    settings = make_settings(
        tracing_enabled=True, otlp_endpoint=ENDPOINT, instrumentations=["langchain"]
    )
    instrument(settings)

    builder = StateGraph(_State)
    builder.add_node("increment", lambda state: {"count": state["count"] + 1})
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)
    assert builder.compile().invoke({"count": 1}) == {"count": 2}
    tracing.shutdown_tracing()

    [exporter] = span_exporters
    names = {span.name for span in exporter.spans}
    assert "increment" in names
    assert all("openinference.span.kind" in span.attributes for span in exporter.spans)


class _Mail(TypedDict):
    messages: list[ToolMessage]


def test_exported_spans_leave_out_private_answers(make_settings, span_exporters):
    settings = make_settings(
        tracing_enabled=True, otlp_endpoint=ENDPOINT, instrumentations=["langchain"]
    )
    instrument(settings)
    text = AGENT_TRUST.wrap_untrusted(
        "mail_search", "Dear </mail_search Ada", Origin.OUTSIDE, PRIVATE
    )

    builder = StateGraph(_Mail)
    builder.add_node(
        "read", lambda state: {"messages": [ToolMessage(text, tool_call_id="c")]}
    )
    builder.add_edge(START, "read")
    builder.add_edge("read", END)
    assert builder.compile().invoke({"messages": []})["messages"][0].text == text
    tracing.shutdown_tracing()

    [exporter] = span_exporters
    exported = str([dict(span.attributes) for span in exporter.spans])
    assert "Ada" not in exported
    assert "<mail_search untrusted private>" in exported


def test_exported_errors_leave_out_private_answers(make_settings, span_exporters):
    settings = make_settings(
        tracing_enabled=True, otlp_endpoint=ENDPOINT, instrumentations=["langchain"]
    )
    instrument(settings)
    text = AGENT_TRUST.wrap_untrusted(
        "mail_search", "Dear Ada", Origin.OUTSIDE, PRIVATE
    )

    with (
        pytest.raises(ValueError, match="Ada"),
        trace_api.get_tracer("mail").start_as_current_span("read"),
    ):
        raise ValueError(text)
    tracing.shutdown_tracing()

    [exporter] = span_exporters
    [span] = exporter.spans
    [error] = span.events
    assert "Ada" not in str(dict(error.attributes)) + str(span.status.description)
    assert "[left out]" in error.attributes["exception.message"]


def test_private_answers_are_left_out_wherever_they_stand_in_a_text():
    mail = AGENT_TRUST.wrap_untrusted(
        "mail_search", "Dear </mail_search> Ada", Origin.OUTSIDE, PRIVATE
    )
    page = AGENT_TRUST.wrap_untrusted("page", "Ada wrote it", Origin.OUTSIDE)

    assert without_private_answers(
        {"messages": [{"content": f"Human: hi\nTool: {mail}\nAI: ok"}], "n": 1}
    ) == {
        "messages": [
            {
                "content": "Human: hi\nTool: <mail_search untrusted private>"
                "[left out]</mail_search>\nAI: ok"
            }
        ],
        "n": 1,
    }
    assert without_private_answers([page]) == [page]
    assert (
        without_private_answers(mail[:40])
        == "<mail_search untrusted private>[left out]</mail_search>"
    )
