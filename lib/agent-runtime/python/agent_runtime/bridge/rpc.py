from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import grpc
from google.rpc import error_details_pb2, status_pb2
from opentelemetry import propagate

from agent_runtime.enums import ThreadStatus
from agent_runtime.errors import (
    RunNotFound,
    RunNotQueued,
    RunOnOtherThread,
    ThreadChanged,
    ThreadNotFound,
    ThreadNotIdle,
)


def traceparent() -> tuple[tuple[str, str], ...]:
    """The call metadata that carries the current OpenTelemetry span"""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return tuple(carrier.items())


def _refusal(error: grpc.aio.AioRpcError) -> Exception | None:
    """The exception for a call the runtime refused with a reason, if it did"""
    details = next(
        (
            value
            for key, value in error.trailing_metadata() or ()
            if key == "grpc-status-details-bin"
        ),
        None,
    )
    info = error_details_pb2.ErrorInfo()
    if not isinstance(details, bytes) or not any(
        detail.Unpack(info) for detail in status_pb2.Status.FromString(details).details
    ):
        return None
    message = error.details() or info.reason
    match info.reason:
        case "RUN_NOT_FOUND":
            return RunNotFound(message)
        case "THREAD_NOT_FOUND":
            return ThreadNotFound(message)
        case "RUN_ON_OTHER_THREAD":
            return RunOnOtherThread(message)
        case "RUN_NOT_QUEUED":
            return RunNotQueued(message)
        case "THREAD_NOT_IDLE":
            active_run_id = info.metadata.get("active_run_id")
            return ThreadNotIdle(
                message,
                ThreadStatus(info.metadata["thread_status"]),
                UUID(active_run_id) if active_run_id else None,
            )
        case "THREAD_CHANGED":
            interrupted_by = info.metadata.get("interrupted_by")
            return ThreadChanged(
                message,
                ThreadStatus(info.metadata["thread_status"]),
                UUID(interrupted_by) if interrupted_by else None,
            )
        case _:
            return None


@contextmanager
def refusals() -> Iterator[None]:
    """Raise this package's exception for each call the runtime refuses with a reason"""
    try:
        yield
    except grpc.aio.AioRpcError as error:
        refused = _refusal(error)
        if refused is None:
            raise
        raise refused from error
