from datetime import UTC, datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from agent_runtime.enums import CancelReason, MultitaskStrategy, RunStatus, ThreadStatus
from agent_runtime.generated.run.v1 import event_pb2, run_pb2, run_service_pb2
from agent_runtime.generated.thread.v1 import thread_pb2


def _run_status(status: run_pb2.RunStatus) -> RunStatus:
    """The run status a message's enum value names"""
    return RunStatus(run_pb2.RunStatus.Name(status).removeprefix("RUN_STATUS_").lower())


class RunRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run_id: UUID
    """The id the caller gave the run"""

    thread_id: UUID
    """The thread whose queue the run is in"""

    graph_id: str
    """The graph whose handler runs it"""

    status: RunStatus
    """Where the run is in its life"""

    multitask_strategy: MultitaskStrategy
    """How the run was placed on a busy thread"""

    yields: bool
    """Whether a person's run replaces it, sending it back to the queue"""

    attempt: int
    """How many times a worker acquired it"""

    drains: int
    """How many of those times it was handed back at a shutdown"""

    cancel_reason: CancelReason | None
    """Why the run was asked to stop or ended cancelled"""

    error_code: str | None
    """The code of an error end, such as timeout or unhandled"""

    error: str | None
    """The message of an error end"""

    result: bytes | None
    """What its handler returned"""

    taken_by: UUID | None
    """The run that took this steer run's input"""

    traceparent: str | None
    """The trace context of the call that created it"""

    created_at: datetime
    """When it was created"""

    started_at: datetime | None
    """When a worker first acquired it"""

    ended_at: datetime | None
    """When it ended"""

    @classmethod
    def from_proto(cls, run: run_pb2.Run) -> Self:
        """Read the run from its message"""
        return cls(
            run_id=UUID(run.run_id),
            thread_id=UUID(run.thread_id),
            graph_id=run.graph_id,
            status=_run_status(run.status),
            multitask_strategy=MultitaskStrategy(
                run_pb2.MultitaskStrategy.Name(run.multitask_strategy)
                .removeprefix("MULTITASK_STRATEGY_")
                .lower()
            ),
            yields=run.yields,
            attempt=run.attempt,
            drains=run.drains,
            cancel_reason=CancelReason(
                run_pb2.CancelReason.Name(run.cancel_reason)
                .removeprefix("CANCEL_REASON_")
                .lower()
            )
            if run.HasField("cancel_reason")
            else None,
            error_code=run.error_code if run.HasField("error_code") else None,
            error=run.error if run.HasField("error") else None,
            result=run.result if run.HasField("result") else None,
            taken_by=UUID(run.taken_by) if run.HasField("taken_by") else None,
            traceparent=run.traceparent if run.HasField("traceparent") else None,
            created_at=run.created_at.ToDatetime(UTC),
            started_at=run.started_at.ToDatetime(UTC)
            if run.HasField("started_at")
            else None,
            ended_at=run.ended_at.ToDatetime(UTC) if run.HasField("ended_at") else None,
        )


class CreatedRunRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run: RunRead
    """The run with the id given, as it is after the call"""

    created: bool
    """False when a run with that id already existed on the thread"""


class RunPageRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    runs: list[RunRead]
    """The page's runs, newest first"""

    next_page_token: str | None
    """The token for the next page, or None on the last page"""


class TakenRunRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run_id: UUID
    """The steer run whose input was taken"""

    input: bytes
    """Its input"""

    @classmethod
    def from_proto(cls, taken: run_pb2.TakenRun) -> Self:
        """Read the taken run from its message"""
        return cls(run_id=UUID(taken.run_id), input=taken.input)


class ThreadRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    thread_id: UUID
    """The id the caller gave the thread"""

    status: ThreadStatus
    """Whether a run is active or the thread is paused"""

    active_run_id: UUID | None
    """The pending or running run"""

    interrupted_by: UUID | None
    """The run whose answer the paused thread waits for"""

    @classmethod
    def from_proto(cls, thread: thread_pb2.Thread) -> Self:
        """Read the thread from its message"""
        return cls(
            thread_id=UUID(thread.thread_id),
            status=ThreadStatus(
                thread_pb2.ThreadStatus.Name(thread.status)
                .removeprefix("THREAD_STATUS_")
                .lower()
            ),
            active_run_id=UUID(thread.active_run_id)
            if thread.HasField("active_run_id")
            else None,
            interrupted_by=UUID(thread.interrupted_by)
            if thread.HasField("interrupted_by")
            else None,
        )


class RunStatusRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    status: RunStatus
    """The run's status when the stream read it"""

    attempt: int
    """The run's attempt when the stream read it"""

    last_event_id: int
    """The run's newest stored event id then, 0 when it has none"""

    @classmethod
    def from_proto(cls, status: run_service_pb2.StreamRunResponse.Status) -> Self:
        """Read the status from its frame"""
        return cls(
            status=_run_status(status.status),
            attempt=status.attempt,
            last_event_id=status.last_event_id,
        )


class RunEventRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The event's id, increasing within the run"""

    attempt: int
    """The attempt that sent it"""

    type: str
    """The type its handler gave it"""

    payload: bytes
    """What its handler sent"""

    @classmethod
    def from_proto(cls, event: event_pb2.StoredEvent) -> Self:
        """Read the event from its message"""
        return cls(
            id=event.id, attempt=event.attempt, type=event.type, payload=event.payload
        )


class RunEndRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run: RunRead
    """The run as it ended"""

    events_pruned: bool
    """Whether the run ended long enough ago that its events are deleted"""

    @classmethod
    def from_proto(cls, end: run_service_pb2.StreamRunResponse.End) -> Self:
        """Read the end from its frame"""
        return cls(run=RunRead.from_proto(end.run), events_pruned=end.events_pruned)
