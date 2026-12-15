from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

import mlflow
import structlog
from mlflow.entities import LiveSpan, SpanType
from mlflow.exceptions import MlflowException
from requests import RequestException

from src.core.config import Settings

RunSource = Literal["real", "eval"]
"""Whether a run answered a user or a test case"""


def configure_run_traces(settings: Settings) -> None:
    """Traces runs and their LangChain and LangGraph calls to the MLflow experiment
    when a tracking URI is set and MLflow answers, else traces nothing"""
    mlflow.tracing.disable()
    if settings.mlflow_tracking_uri is None:
        return
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    try:
        mlflow.set_experiment(settings.evals.experiment)
    except (MlflowException, RequestException):
        structlog.stdlib.get_logger().exception(
            "runs are not traced: MLflow is unreachable"
        )
        return
    mlflow.langchain.autolog(silent=True, run_tracer_inline=True)
    mlflow.tracing.enable()


def shutdown_run_traces() -> None:
    """Sends the traces still queued and stops tracing"""
    mlflow.flush_trace_async_logging()
    mlflow.langchain.autolog(disable=True, silent=True)
    mlflow.tracing.disable()


@contextmanager
def traced_run(
    agent: str,
    user_id: str,
    thread_id: str,
    run_id: str,
    mode: str,
    source: RunSource,
    question: str,
) -> Iterator[LiveSpan]:
    """A trace of one run with the question as its input, tagged with the run, its
    mode and source, its user and its thread as the session"""
    with mlflow.start_span(name=agent, span_type=SpanType.AGENT) as span:
        mlflow.update_current_trace(
            tags={"agent": agent, "run_id": run_id, "mode": mode, "source": source},
            user=user_id,
            session_id=thread_id,
            client_request_id=run_id,
        )
        span.set_inputs({"question": question, "mode": mode})
        yield span
