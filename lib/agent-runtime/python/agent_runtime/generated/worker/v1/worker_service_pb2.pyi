import datetime

from agent_runtime.generated.checkpoint.v1 import checkpoint_pb2 as _checkpoint_pb2
from agent_runtime.generated.checkpoint.v1 import write_pb2 as _write_pb2
from agent_runtime.generated.run.v1 import run_pb2 as _run_pb2
from agent_runtime.generated.worker.v1 import dispatch_pb2 as _dispatch_pb2
from google.protobuf import duration_pb2 as _duration_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class DispatchRequest(_message.Message):
    __slots__ = ("acquire_run", "stop_waiting", "publish_events", "put_checkpoint", "put_writes", "take_steers", "release_run")
    ACQUIRE_RUN_FIELD_NUMBER: _ClassVar[int]
    STOP_WAITING_FIELD_NUMBER: _ClassVar[int]
    PUBLISH_EVENTS_FIELD_NUMBER: _ClassVar[int]
    PUT_CHECKPOINT_FIELD_NUMBER: _ClassVar[int]
    PUT_WRITES_FIELD_NUMBER: _ClassVar[int]
    TAKE_STEERS_FIELD_NUMBER: _ClassVar[int]
    RELEASE_RUN_FIELD_NUMBER: _ClassVar[int]
    acquire_run: _dispatch_pb2.AcquireRun
    stop_waiting: _dispatch_pb2.StopWaiting
    publish_events: _dispatch_pb2.PublishEvents
    put_checkpoint: _checkpoint_pb2.PutCheckpoint
    put_writes: _write_pb2.PutWrites
    take_steers: _dispatch_pb2.TakeSteers
    release_run: _dispatch_pb2.ReleaseRun
    def __init__(self, acquire_run: _Optional[_Union[_dispatch_pb2.AcquireRun, _Mapping]] = ..., stop_waiting: _Optional[_Union[_dispatch_pb2.StopWaiting, _Mapping]] = ..., publish_events: _Optional[_Union[_dispatch_pb2.PublishEvents, _Mapping]] = ..., put_checkpoint: _Optional[_Union[_checkpoint_pb2.PutCheckpoint, _Mapping]] = ..., put_writes: _Optional[_Union[_write_pb2.PutWrites, _Mapping]] = ..., take_steers: _Optional[_Union[_dispatch_pb2.TakeSteers, _Mapping]] = ..., release_run: _Optional[_Union[_dispatch_pb2.ReleaseRun, _Mapping]] = ...) -> None: ...

class DispatchResponse(_message.Message):
    __slots__ = ("run_acquired", "waiting_stopped", "checkpoint_saved", "writes_saved", "steers_taken", "run_released", "cancel_requested", "run_lost")
    RUN_ACQUIRED_FIELD_NUMBER: _ClassVar[int]
    WAITING_STOPPED_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_SAVED_FIELD_NUMBER: _ClassVar[int]
    WRITES_SAVED_FIELD_NUMBER: _ClassVar[int]
    STEERS_TAKEN_FIELD_NUMBER: _ClassVar[int]
    RUN_RELEASED_FIELD_NUMBER: _ClassVar[int]
    CANCEL_REQUESTED_FIELD_NUMBER: _ClassVar[int]
    RUN_LOST_FIELD_NUMBER: _ClassVar[int]
    run_acquired: _dispatch_pb2.RunAcquired
    waiting_stopped: _dispatch_pb2.WaitingStopped
    checkpoint_saved: _dispatch_pb2.CheckpointSaved
    writes_saved: _dispatch_pb2.WritesSaved
    steers_taken: _dispatch_pb2.SteersTaken
    run_released: _dispatch_pb2.RunReleased
    cancel_requested: _dispatch_pb2.CancelRequested
    run_lost: _dispatch_pb2.RunLost
    def __init__(self, run_acquired: _Optional[_Union[_dispatch_pb2.RunAcquired, _Mapping]] = ..., waiting_stopped: _Optional[_Union[_dispatch_pb2.WaitingStopped, _Mapping]] = ..., checkpoint_saved: _Optional[_Union[_dispatch_pb2.CheckpointSaved, _Mapping]] = ..., writes_saved: _Optional[_Union[_dispatch_pb2.WritesSaved, _Mapping]] = ..., steers_taken: _Optional[_Union[_dispatch_pb2.SteersTaken, _Mapping]] = ..., run_released: _Optional[_Union[_dispatch_pb2.RunReleased, _Mapping]] = ..., cancel_requested: _Optional[_Union[_dispatch_pb2.CancelRequested, _Mapping]] = ..., run_lost: _Optional[_Union[_dispatch_pb2.RunLost, _Mapping]] = ...) -> None: ...

class PullEndedRunsRequest(_message.Message):
    __slots__ = ("graph_ids", "limit", "wait")
    GRAPH_IDS_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    WAIT_FIELD_NUMBER: _ClassVar[int]
    graph_ids: _containers.RepeatedScalarFieldContainer[str]
    limit: int
    wait: _duration_pb2.Duration
    def __init__(self, graph_ids: _Optional[_Iterable[str]] = ..., limit: _Optional[int] = ..., wait: _Optional[_Union[datetime.timedelta, _duration_pb2.Duration, _Mapping]] = ...) -> None: ...

class PullEndedRunsResponse(_message.Message):
    __slots__ = ("runs", "ack_deadline")
    RUNS_FIELD_NUMBER: _ClassVar[int]
    ACK_DEADLINE_FIELD_NUMBER: _ClassVar[int]
    runs: _containers.RepeatedCompositeFieldContainer[_run_pb2.Run]
    ack_deadline: _duration_pb2.Duration
    def __init__(self, runs: _Optional[_Iterable[_Union[_run_pb2.Run, _Mapping]]] = ..., ack_deadline: _Optional[_Union[datetime.timedelta, _duration_pb2.Duration, _Mapping]] = ...) -> None: ...

class AcknowledgeEndedRunsRequest(_message.Message):
    __slots__ = ("run_ids",)
    RUN_IDS_FIELD_NUMBER: _ClassVar[int]
    run_ids: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, run_ids: _Optional[_Iterable[str]] = ...) -> None: ...

class AcknowledgeEndedRunsResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...
