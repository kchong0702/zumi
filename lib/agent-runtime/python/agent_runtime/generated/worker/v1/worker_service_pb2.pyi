import datetime

from agent_runtime.generated.checkpoint.v1 import checkpoint_pb2 as _checkpoint_pb2
from agent_runtime.generated.checkpoint.v1 import write_pb2 as _write_pb2
from agent_runtime.generated.run.v1 import event_pb2 as _event_pb2
from agent_runtime.generated.run.v1 import run_pb2 as _run_pb2
from google.protobuf import duration_pb2 as _duration_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class LeaseRequest(_message.Message):
    __slots__ = ("acquire", "stop", "events", "put_checkpoint", "put_writes", "take_steers", "finish", "requeue", "retry")
    class Acquire(_message.Message):
        __slots__ = ("graph_ids",)
        GRAPH_IDS_FIELD_NUMBER: _ClassVar[int]
        graph_ids: _containers.RepeatedScalarFieldContainer[str]
        def __init__(self, graph_ids: _Optional[_Iterable[str]] = ...) -> None: ...
    class Stop(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Events(_message.Message):
        __slots__ = ("events",)
        EVENTS_FIELD_NUMBER: _ClassVar[int]
        events: _containers.RepeatedCompositeFieldContainer[_event_pb2.Event]
        def __init__(self, events: _Optional[_Iterable[_Union[_event_pb2.Event, _Mapping]]] = ...) -> None: ...
    class TakeSteers(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Finish(_message.Message):
        __slots__ = ("status", "error_code", "error", "result")
        STATUS_FIELD_NUMBER: _ClassVar[int]
        ERROR_CODE_FIELD_NUMBER: _ClassVar[int]
        ERROR_FIELD_NUMBER: _ClassVar[int]
        RESULT_FIELD_NUMBER: _ClassVar[int]
        status: _run_pb2.RunStatus
        error_code: str
        error: str
        result: bytes
        def __init__(self, status: _Optional[_Union[_run_pb2.RunStatus, str]] = ..., error_code: _Optional[str] = ..., error: _Optional[str] = ..., result: _Optional[bytes] = ...) -> None: ...
    class Requeue(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Retry(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    ACQUIRE_FIELD_NUMBER: _ClassVar[int]
    STOP_FIELD_NUMBER: _ClassVar[int]
    EVENTS_FIELD_NUMBER: _ClassVar[int]
    PUT_CHECKPOINT_FIELD_NUMBER: _ClassVar[int]
    PUT_WRITES_FIELD_NUMBER: _ClassVar[int]
    TAKE_STEERS_FIELD_NUMBER: _ClassVar[int]
    FINISH_FIELD_NUMBER: _ClassVar[int]
    REQUEUE_FIELD_NUMBER: _ClassVar[int]
    RETRY_FIELD_NUMBER: _ClassVar[int]
    acquire: LeaseRequest.Acquire
    stop: LeaseRequest.Stop
    events: LeaseRequest.Events
    put_checkpoint: _checkpoint_pb2.PutCheckpoint
    put_writes: _write_pb2.PutWrites
    take_steers: LeaseRequest.TakeSteers
    finish: LeaseRequest.Finish
    requeue: LeaseRequest.Requeue
    retry: LeaseRequest.Retry
    def __init__(self, acquire: _Optional[_Union[LeaseRequest.Acquire, _Mapping]] = ..., stop: _Optional[_Union[LeaseRequest.Stop, _Mapping]] = ..., events: _Optional[_Union[LeaseRequest.Events, _Mapping]] = ..., put_checkpoint: _Optional[_Union[_checkpoint_pb2.PutCheckpoint, _Mapping]] = ..., put_writes: _Optional[_Union[_write_pb2.PutWrites, _Mapping]] = ..., take_steers: _Optional[_Union[LeaseRequest.TakeSteers, _Mapping]] = ..., finish: _Optional[_Union[LeaseRequest.Finish, _Mapping]] = ..., requeue: _Optional[_Union[LeaseRequest.Requeue, _Mapping]] = ..., retry: _Optional[_Union[LeaseRequest.Retry, _Mapping]] = ...) -> None: ...

class LeaseResponse(_message.Message):
    __slots__ = ("leased", "stopped", "saved", "steers", "cancel", "lost", "done")
    class Leased(_message.Message):
        __slots__ = ("run", "input", "resuming", "steered")
        RUN_FIELD_NUMBER: _ClassVar[int]
        INPUT_FIELD_NUMBER: _ClassVar[int]
        RESUMING_FIELD_NUMBER: _ClassVar[int]
        STEERED_FIELD_NUMBER: _ClassVar[int]
        run: _run_pb2.Run
        input: bytes
        resuming: bool
        steered: _containers.RepeatedCompositeFieldContainer[_run_pb2.TakenRun]
        def __init__(self, run: _Optional[_Union[_run_pb2.Run, _Mapping]] = ..., input: _Optional[bytes] = ..., resuming: _Optional[bool] = ..., steered: _Optional[_Iterable[_Union[_run_pb2.TakenRun, _Mapping]]] = ...) -> None: ...
    class Stopped(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Saved(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Steers(_message.Message):
        __slots__ = ("runs",)
        RUNS_FIELD_NUMBER: _ClassVar[int]
        runs: _containers.RepeatedCompositeFieldContainer[_run_pb2.TakenRun]
        def __init__(self, runs: _Optional[_Iterable[_Union[_run_pb2.TakenRun, _Mapping]]] = ...) -> None: ...
    class Cancel(_message.Message):
        __slots__ = ("reason",)
        REASON_FIELD_NUMBER: _ClassVar[int]
        reason: _run_pb2.CancelReason
        def __init__(self, reason: _Optional[_Union[_run_pb2.CancelReason, str]] = ...) -> None: ...
    class Lost(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Done(_message.Message):
        __slots__ = ("run",)
        RUN_FIELD_NUMBER: _ClassVar[int]
        run: _run_pb2.Run
        def __init__(self, run: _Optional[_Union[_run_pb2.Run, _Mapping]] = ...) -> None: ...
    LEASED_FIELD_NUMBER: _ClassVar[int]
    STOPPED_FIELD_NUMBER: _ClassVar[int]
    SAVED_FIELD_NUMBER: _ClassVar[int]
    STEERS_FIELD_NUMBER: _ClassVar[int]
    CANCEL_FIELD_NUMBER: _ClassVar[int]
    LOST_FIELD_NUMBER: _ClassVar[int]
    DONE_FIELD_NUMBER: _ClassVar[int]
    leased: LeaseResponse.Leased
    stopped: LeaseResponse.Stopped
    saved: LeaseResponse.Saved
    steers: LeaseResponse.Steers
    cancel: LeaseResponse.Cancel
    lost: LeaseResponse.Lost
    done: LeaseResponse.Done
    def __init__(self, leased: _Optional[_Union[LeaseResponse.Leased, _Mapping]] = ..., stopped: _Optional[_Union[LeaseResponse.Stopped, _Mapping]] = ..., saved: _Optional[_Union[LeaseResponse.Saved, _Mapping]] = ..., steers: _Optional[_Union[LeaseResponse.Steers, _Mapping]] = ..., cancel: _Optional[_Union[LeaseResponse.Cancel, _Mapping]] = ..., lost: _Optional[_Union[LeaseResponse.Lost, _Mapping]] = ..., done: _Optional[_Union[LeaseResponse.Done, _Mapping]] = ...) -> None: ...

class PullRunEndsRequest(_message.Message):
    __slots__ = ("graph_ids", "limit", "wait")
    GRAPH_IDS_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    WAIT_FIELD_NUMBER: _ClassVar[int]
    graph_ids: _containers.RepeatedScalarFieldContainer[str]
    limit: int
    wait: _duration_pb2.Duration
    def __init__(self, graph_ids: _Optional[_Iterable[str]] = ..., limit: _Optional[int] = ..., wait: _Optional[_Union[datetime.timedelta, _duration_pb2.Duration, _Mapping]] = ...) -> None: ...

class PullRunEndsResponse(_message.Message):
    __slots__ = ("runs", "ack_deadline")
    RUNS_FIELD_NUMBER: _ClassVar[int]
    ACK_DEADLINE_FIELD_NUMBER: _ClassVar[int]
    runs: _containers.RepeatedCompositeFieldContainer[_run_pb2.Run]
    ack_deadline: _duration_pb2.Duration
    def __init__(self, runs: _Optional[_Iterable[_Union[_run_pb2.Run, _Mapping]]] = ..., ack_deadline: _Optional[_Union[datetime.timedelta, _duration_pb2.Duration, _Mapping]] = ...) -> None: ...

class AcknowledgeRunEndsRequest(_message.Message):
    __slots__ = ("run_ids",)
    RUN_IDS_FIELD_NUMBER: _ClassVar[int]
    run_ids: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, run_ids: _Optional[_Iterable[str]] = ...) -> None: ...

class AcknowledgeRunEndsResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...
