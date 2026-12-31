from agent_runtime.generated.checkpoint.v1 import checkpoint_pb2 as _checkpoint_pb2
from agent_runtime.generated.checkpoint.v1 import write_pb2 as _write_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class GetCheckpointTupleRequest(_message.Message):
    __slots__ = ("thread_id", "checkpoint_ns", "checkpoint_id")
    THREAD_ID_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_NS_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_ID_FIELD_NUMBER: _ClassVar[int]
    thread_id: str
    checkpoint_ns: str
    checkpoint_id: str
    def __init__(self, thread_id: _Optional[str] = ..., checkpoint_ns: _Optional[str] = ..., checkpoint_id: _Optional[str] = ...) -> None: ...

class GetCheckpointTupleResponse(_message.Message):
    __slots__ = ("tuple",)
    TUPLE_FIELD_NUMBER: _ClassVar[int]
    tuple: _checkpoint_pb2.CheckpointTuple
    def __init__(self, tuple: _Optional[_Union[_checkpoint_pb2.CheckpointTuple, _Mapping]] = ...) -> None: ...

class ListCheckpointsRequest(_message.Message):
    __slots__ = ("thread_id", "checkpoint_ns", "metadata_filter", "before_checkpoint_id", "limit")
    THREAD_ID_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_NS_FIELD_NUMBER: _ClassVar[int]
    METADATA_FILTER_FIELD_NUMBER: _ClassVar[int]
    BEFORE_CHECKPOINT_ID_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    thread_id: str
    checkpoint_ns: str
    metadata_filter: bytes
    before_checkpoint_id: str
    limit: int
    def __init__(self, thread_id: _Optional[str] = ..., checkpoint_ns: _Optional[str] = ..., metadata_filter: _Optional[bytes] = ..., before_checkpoint_id: _Optional[str] = ..., limit: _Optional[int] = ...) -> None: ...

class ListCheckpointsResponse(_message.Message):
    __slots__ = ("tuple",)
    TUPLE_FIELD_NUMBER: _ClassVar[int]
    tuple: _checkpoint_pb2.CheckpointTuple
    def __init__(self, tuple: _Optional[_Union[_checkpoint_pb2.CheckpointTuple, _Mapping]] = ...) -> None: ...

class GetDeltaChannelHistoryRequest(_message.Message):
    __slots__ = ("thread_id", "checkpoint_ns", "checkpoint_id", "channels")
    THREAD_ID_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_NS_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_ID_FIELD_NUMBER: _ClassVar[int]
    CHANNELS_FIELD_NUMBER: _ClassVar[int]
    thread_id: str
    checkpoint_ns: str
    checkpoint_id: str
    channels: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, thread_id: _Optional[str] = ..., checkpoint_ns: _Optional[str] = ..., checkpoint_id: _Optional[str] = ..., channels: _Optional[_Iterable[str]] = ...) -> None: ...

class GetDeltaChannelHistoryResponse(_message.Message):
    __slots__ = ("channels",)
    class ChannelsEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: _checkpoint_pb2.ChannelHistory
        def __init__(self, key: _Optional[str] = ..., value: _Optional[_Union[_checkpoint_pb2.ChannelHistory, _Mapping]] = ...) -> None: ...
    CHANNELS_FIELD_NUMBER: _ClassVar[int]
    channels: _containers.MessageMap[str, _checkpoint_pb2.ChannelHistory]
    def __init__(self, channels: _Optional[_Mapping[str, _checkpoint_pb2.ChannelHistory]] = ...) -> None: ...

class PutCheckpointRequest(_message.Message):
    __slots__ = ("thread_id", "checkpoint")
    THREAD_ID_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_FIELD_NUMBER: _ClassVar[int]
    thread_id: str
    checkpoint: _checkpoint_pb2.PutCheckpoint
    def __init__(self, thread_id: _Optional[str] = ..., checkpoint: _Optional[_Union[_checkpoint_pb2.PutCheckpoint, _Mapping]] = ...) -> None: ...

class PutCheckpointResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class PutWritesRequest(_message.Message):
    __slots__ = ("thread_id", "writes")
    THREAD_ID_FIELD_NUMBER: _ClassVar[int]
    WRITES_FIELD_NUMBER: _ClassVar[int]
    thread_id: str
    writes: _write_pb2.PutWrites
    def __init__(self, thread_id: _Optional[str] = ..., writes: _Optional[_Union[_write_pb2.PutWrites, _Mapping]] = ...) -> None: ...

class PutWritesResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class DeleteThreadCheckpointsRequest(_message.Message):
    __slots__ = ("thread_id",)
    THREAD_ID_FIELD_NUMBER: _ClassVar[int]
    thread_id: str
    def __init__(self, thread_id: _Optional[str] = ...) -> None: ...

class DeleteThreadCheckpointsResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...
