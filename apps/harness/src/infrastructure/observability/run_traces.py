import asyncio
import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from typing import Literal
from uuid import UUID

import mlflow
import structlog
from mlflow.entities import AssessmentSource, Feedback, LiveSpan, SpanType
from mlflow.exceptions import MlflowException
from mlflow.genai import review_queues
from mlflow.protos.databricks_pb2 import RESOURCE_ALREADY_EXISTS, ErrorCode
from requests import RequestException

from src.core.config import Settings
from src.infrastructure.observability.errors import (
    MlflowUnreachable,
    RunsNotTraced,
    TraceNotFound,
)
from src.infrastructure.observability.private_answers import (
    clean_errors,
    without_private_answers,
)

RunSource = Literal["real", "eval"]
"""Whether a run answered a user or a test case"""

_review_queue: str | None = None
"""The review queue that failing traces go to, none while runs aren't traced"""

_failed: set[str] = set()
"""The traces of the runs going on that failed a check"""

_calls: ThreadPoolExecutor | None = None
"""The threads that make MLflow calls apart from the runs"""

_pending: set[Future[None]] = set()
"""The MLflow calls those threads haven't finished"""

_stopping = threading.Event()
"""Set once tracing stops, which ends the wait for MLflow to answer"""

_switch = threading.Lock()
"""Held while tracing is turned on or off"""


def _submit(call: Callable[[], None]) -> None:
    """Makes call on the MLflow threads when there are any"""
    if _calls is None:
        return
    future = _calls.submit(call)
    _pending.add(future)
    future.add_done_callback(_pending.discard)


def _leave_out_private_answers(span: LiveSpan) -> None:
    """Leaves what the user's connected accounts answered out of the ended span"""
    span.set_inputs(without_private_answers(span.inputs))
    span.set_outputs(without_private_answers(span.outputs))
    clean_errors(span._span)


def _connect(settings: Settings, stopping: threading.Event) -> None:
    """Traces runs once MLflow finds or makes the experiment, asking again every
    [evals] reconnect_s and logging only the first failure, until stopping is set"""
    global _review_queue
    failed = False
    while True:
        try:
            mlflow.set_experiment(settings.evals.experiment)
            break
        except (MlflowException, RequestException):
            if not failed:
                structlog.stdlib.get_logger().exception(
                    "runs are not traced until MLflow answers"
                )
            failed = True
        if stopping.wait(settings.evals.reconnect_s):
            return
    with _switch:
        if stopping.is_set():
            return
        mlflow.tracing.configure(span_processors=[_leave_out_private_answers])
        mlflow.langchain.autolog(silent=True, run_tracer_inline=True)
        mlflow.tracing.enable()
        _review_queue = settings.evals.review_queue


def configure_run_traces(settings: Settings) -> threading.Thread | None:
    """Traces runs and their LangChain and LangGraph calls to the MLflow experiment
    once MLflow answers, waiting for it on a thread of its own, which it returns;
    traces nothing without a tracking URI"""
    global _review_queue, _calls, _stopping
    with _switch:
        _stopping.set()
        _stopping = threading.Event()
        _review_queue = None
        mlflow.tracing.disable()
    if settings.mlflow_tracking_uri is None:
        return None
    os.environ["MLFLOW_HTTP_REQUEST_TIMEOUT"] = str(settings.evals.mlflow_timeout_s)
    os.environ["MLFLOW_HTTP_REQUEST_MAX_RETRIES"] = str(settings.evals.mlflow_retries)
    _calls = ThreadPoolExecutor(
        settings.evals.mlflow_workers, thread_name_prefix="mlflow"
    )
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.tracing.disable()
    connecting = threading.Thread(
        target=_connect, args=(settings, _stopping), name="mlflow-connect", daemon=True
    )
    connecting.start()
    return connecting


def shutdown_run_traces(grace_s: float) -> None:
    """Sends the traces still queued and stops tracing, waiting at most grace_s for
    MLflow"""
    global _review_queue, _calls
    with _switch:
        _stopping.set()
        _review_queue = None
    _submit(mlflow.flush_trace_async_logging)
    wait(list(_pending), timeout=grace_s)
    if _calls is not None:
        _calls.shutdown(wait=False, cancel_futures=True)
    _calls = None
    mlflow.langchain.autolog(disable=True, silent=True)
    mlflow.tracing.disable()


def _review(queue: str, trace_id: str) -> None:
    """Adds the trace to the review queue named queue, made on first use"""
    try:
        found = review_queues.get_review_queue(name=queue)
    except MlflowException:
        try:
            found = review_queues.create_review_queue(queue, queue_type="custom")
        except MlflowException as error:
            if error.error_code != ErrorCode.Name(RESOURCE_ALREADY_EXISTS):
                raise
            found = review_queues.get_review_queue(name=queue)
    review_queues.add_items_to_review_queue(found.queue_id, item_ids=[trace_id])


def _send_to_review(queue: str, trace_id: str) -> None:
    """Sends the ended trace to the review queue once MLflow has it; logs MLflow
    failing instead of raising"""
    try:
        mlflow.flush_trace_async_logging()
        _review(queue, trace_id)
    except (MlflowException, RequestException):
        structlog.stdlib.get_logger().exception(
            "the trace could not be sent to review", trace_id=trace_id
        )


@contextmanager
def traced_run(
    agent: str,
    user_id: str,
    thread_id: str,
    run_id: UUID,
    mode: str,
    source: RunSource,
    question: str,
) -> Iterator[LiveSpan]:
    """A trace of one run with the question as its input, tagged with the run, its
    mode and source, its user and its thread as the session; a real run that failed a
    check sends it to review once it ends, apart from the run"""
    with mlflow.start_span(name=agent, span_type=SpanType.AGENT) as span:
        mlflow.update_current_trace(
            tags={
                "agent": agent,
                "run_id": str(run_id),
                "mode": mode,
                "source": source,
            },
            user=user_id,
            session_id=thread_id,
            client_request_id=str(run_id),
        )
        span.set_inputs({"question": question, "mode": mode})
        try:
            yield span
        finally:
            failed = span.trace_id in _failed
            _failed.discard(span.trace_id)
    queue = _review_queue
    if source == "real" and failed and queue is not None:
        _submit(lambda: _send_to_review(queue, span.trace_id))


def log_check(name: str, passed: bool, rationale: str, model: str | None) -> None:
    """Logs whether the run passed a check, and why, as feedback on the run's trace,
    from the model that judged it or else from code; nothing when untraced"""
    trace_id = mlflow.get_active_trace_id()
    if trace_id is None:
        return
    if not passed:
        _failed.add(trace_id)
    mlflow.log_feedback(
        trace_id=trace_id,
        name=name,
        value=passed,
        rationale=rationale,
        source=AssessmentSource(source_type="CODE", source_id="harness")
        if model is None
        else AssessmentSource(source_type="LLM_JUDGE", source_id=model),
    )


def _rate(
    queue: str, run_id: UUID, user_id: str, helpful: bool, comment: str | None
) -> None:
    """Records the user's rating as feedback on the run's latest trace, replacing
    their earlier one, and sends an unhelpful one to the review queue"""
    mlflow.flush_trace_async_logging()
    traces = mlflow.search_traces(
        filter_string=f"trace.client_request_id = '{run_id}'",
        order_by=["timestamp_ms DESC"],
        max_results=1,
        return_type="list",
    )
    if not traces:
        raise TraceNotFound(run_id)
    trace_id = traces[0].info.trace_id
    source = AssessmentSource(source_type="HUMAN", source_id=user_id)
    earlier = next(
        (
            assessment
            for assessment in traces[0].info.assessments
            if isinstance(assessment, Feedback)
            and assessment.name == "user_rating"
            and assessment.source.source_id == user_id
            and assessment.valid is not False
        ),
        None,
    )
    if earlier is None:
        mlflow.log_feedback(
            trace_id=trace_id,
            name="user_rating",
            value=helpful,
            rationale=comment,
            source=source,
        )
    else:
        mlflow.override_feedback(
            trace_id=trace_id,
            assessment_id=earlier.assessment_id,
            value=helpful,
            rationale=comment,
            source=source,
        )
    if not helpful:
        _review(queue, trace_id)


async def rate_run(
    run_id: UUID, user_id: str, helpful: bool, comment: str | None, timeout_s: float
) -> None:
    """Records the user's rating of the run's answer, with their comment, as feedback
    on its latest trace on the MLflow threads, replacing their earlier rating; raises
    RunsNotTraced, TraceNotFound, or MlflowUnreachable after timeout_s"""
    queue = _review_queue
    if queue is None or _calls is None:
        raise RunsNotTraced
    try:
        await asyncio.wait_for(
            asyncio.wrap_future(
                _calls.submit(_rate, queue, run_id, user_id, helpful, comment)
            ),
            timeout_s,
        )
    except (TimeoutError, MlflowException, RequestException) as error:
        raise MlflowUnreachable from error
