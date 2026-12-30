from agent_runtime.generated.run.v1 import event_pb2 as _event_pb2
from agent_runtime.generated.run.v1 import run_pb2 as _run_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class AcquireRun(_message.Message):
    __slots__ = ("graph_ids",)
    GRAPH_IDS_FIELD_NUMBER: _ClassVar[int]
    graph_ids: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, graph_ids: _Optional[_Iterable[str]] = ...) -> None: ...

class RunAcquired(_message.Message):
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

class StopWaiting(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class WaitingStopped(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class PublishEvents(_message.Message):
    __slots__ = ("events",)
    EVENTS_FIELD_NUMBER: _ClassVar[int]
    events: _containers.RepeatedCompositeFieldContainer[_event_pb2.Event]
    def __init__(self, events: _Optional[_Iterable[_Union[_event_pb2.Event, _Mapping]]] = ...) -> None: ...

class CheckpointSaved(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class WritesSaved(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class TakeSteers(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class SteersTaken(_message.Message):
    __slots__ = ("runs",)
    RUNS_FIELD_NUMBER: _ClassVar[int]
    runs: _containers.RepeatedCompositeFieldContainer[_run_pb2.TakenRun]
    def __init__(self, runs: _Optional[_Iterable[_Union[_run_pb2.TakenRun, _Mapping]]] = ...) -> None: ...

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

class ReleaseRun(_message.Message):
    __slots__ = ("finish", "requeue", "retry")
    FINISH_FIELD_NUMBER: _ClassVar[int]
    REQUEUE_FIELD_NUMBER: _ClassVar[int]
    RETRY_FIELD_NUMBER: _ClassVar[int]
    finish: Finish
    requeue: Requeue
    retry: Retry
    def __init__(self, finish: _Optional[_Union[Finish, _Mapping]] = ..., requeue: _Optional[_Union[Requeue, _Mapping]] = ..., retry: _Optional[_Union[Retry, _Mapping]] = ...) -> None: ...

class RunReleased(_message.Message):
    __slots__ = ("run",)
    RUN_FIELD_NUMBER: _ClassVar[int]
    run: _run_pb2.Run
    def __init__(self, run: _Optional[_Union[_run_pb2.Run, _Mapping]] = ...) -> None: ...

class CancelRequested(_message.Message):
    __slots__ = ("reason",)
    REASON_FIELD_NUMBER: _ClassVar[int]
    reason: _run_pb2.CancelReason
    def __init__(self, reason: _Optional[_Union[_run_pb2.CancelReason, str]] = ...) -> None: ...

class RunLost(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...
