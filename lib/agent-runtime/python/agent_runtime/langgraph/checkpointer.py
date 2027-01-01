import asyncio
import json
import random
from collections.abc import AsyncIterator, Coroutine, Iterator, Mapping, Sequence
from typing import Any, override
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    DeltaChannelHistory,
    get_checkpoint_id,
    get_serializable_checkpoint_metadata,
)
from langgraph.checkpoint.serde.base import SerializerProtocol

from agent_runtime.errors import RunLost
from agent_runtime.generated.checkpoint.v1 import (
    checkpoint_pb2,
    checkpoint_service_pb2,
    checkpoint_service_pb2_grpc,
    write_pb2,
)
from agent_runtime.rpc.errors import refusals
from agent_runtime.rpc.tracing import traceparent
from agent_runtime.runtime import AgentRuntime
from agent_runtime.worker.context import RunContext, find_run


async def _collect[T](items: AsyncIterator[T]) -> list[T]:
    """Every item of the iterator"""
    return [item async for item in items]


class GrpcCheckpointer(BaseCheckpointSaver[str]):
    def __init__(
        self, runtime: AgentRuntime, *, serde: SerializerProtocol | None = None
    ) -> None:
        """Keep LangGraph checkpoints in the runtime, over the run's dispatch stream inside a run"""
        super().__init__(serde=serde)
        self._stub = checkpoint_service_pb2_grpc.CheckpointServiceStub(runtime.channel)
        self._loop = asyncio.get_running_loop()

    def _load(self, value: checkpoint_pb2.TypedValue) -> Any:
        """The value a typed value holds"""
        return self.serde.loads_typed((value.type, value.value))

    def _tuple(self, stored: checkpoint_pb2.CheckpointTuple) -> CheckpointTuple:
        """The checkpoint tuple with its channel values read from its blobs"""
        checkpoint: Checkpoint = self._load(stored.checkpoint)
        checkpoint["channel_values"] = {
            blob.channel: self.serde.loads_typed((blob.type, blob.value))
            for blob in stored.blobs
            if blob.type != "empty"
        }
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": stored.thread_id,
                    "checkpoint_ns": stored.checkpoint_ns,
                    "checkpoint_id": stored.checkpoint_id,
                }
            },
            checkpoint=checkpoint,
            metadata=json.loads(stored.metadata),
            parent_config={
                "configurable": {
                    "thread_id": stored.thread_id,
                    "checkpoint_ns": stored.checkpoint_ns,
                    "checkpoint_id": stored.parent_checkpoint_id,
                }
            }
            if stored.HasField("parent_checkpoint_id")
            else None,
            pending_writes=[
                (
                    write.task_id,
                    write.channel,
                    self.serde.loads_typed((write.type, write.value)),
                )
                for write in stored.pending_writes
            ],
        )

    def _blob(
        self, channel: str, version: str | float, values: dict[str, Any]
    ) -> checkpoint_pb2.Blob:
        """The blob of the channel's value at the version, empty when it has none"""
        if channel not in values:
            return checkpoint_pb2.Blob(
                channel=channel, version=str(version), type="empty"
            )
        kind, value = self.serde.dumps_typed(values[channel])
        return checkpoint_pb2.Blob(
            channel=channel, version=str(version), type=kind, value=value
        )

    def _context(self, config: RunnableConfig) -> RunContext | None:
        """The context of the run a save on the config belongs to, or None outside a run"""
        configurable = config.get("configurable", {})
        run_id = configurable.get("run_id")
        if run_id is None:
            return None
        ctx = find_run(UUID(str(run_id)))
        if ctx is None:
            raise RunLost(f"this process is not running run {run_id}")
        return ctx if ctx.run.thread_id == UUID(configurable["thread_id"]) else None

    def _on_loop[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        """Run the coroutine on the runtime's event loop from another thread"""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            coroutine.close()
            raise asyncio.InvalidStateError(
                "on the runtime's event loop, call the checkpointer's async methods"
            )
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result()

    @override
    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        """The config's checkpoint, or the latest one, with its pending writes"""
        configurable = config.get("configurable", {})
        with refusals():
            response = await self._stub.GetCheckpointTuple(
                checkpoint_service_pb2.GetCheckpointTupleRequest(
                    thread_id=configurable["thread_id"],
                    checkpoint_ns=configurable.get("checkpoint_ns", ""),
                    checkpoint_id=get_checkpoint_id(config),
                ),
                metadata=traceparent(),
            )
        return self._tuple(response.tuple) if response.HasField("tuple") else None

    @override
    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        """The checkpoints that match the config and filter, newest first"""
        configurable = config.get("configurable", {}) if config else {}
        checkpoint_id = configurable.get("checkpoint_id")
        call = self._stub.ListCheckpoints(
            checkpoint_service_pb2.ListCheckpointsRequest(
                thread_id=configurable.get("thread_id"),
                checkpoint_ns=configurable.get("checkpoint_ns"),
                metadata_filter=json.dumps(filter).encode() if filter else None,
                before_checkpoint_id=get_checkpoint_id(before) if before else None,
                limit=None if checkpoint_id else limit or None,
            ),
            metadata=traceparent(),
        )
        with refusals():
            async for response in call:
                stored = response.tuple
                if checkpoint_id is None or stored.checkpoint_id == checkpoint_id:
                    yield self._tuple(stored)

    @override
    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        """Save the checkpoint with its new blobs, over the run's dispatch stream inside a run"""
        configurable = config.get("configurable", {})
        kind, value = self.serde.dumps_typed({**checkpoint, "channel_values": {}})
        put = checkpoint_pb2.PutCheckpoint(
            checkpoint_ns=configurable.get("checkpoint_ns", ""),
            checkpoint_id=checkpoint["id"],
            parent_checkpoint_id=configurable.get("checkpoint_id"),
            checkpoint=checkpoint_pb2.TypedValue(type=kind, value=value),
            channel_versions=json.dumps(checkpoint["channel_versions"]).encode(),
            metadata=json.dumps(
                get_serializable_checkpoint_metadata(config, metadata)
            ).encode(),
            blobs=[
                self._blob(channel, version, checkpoint["channel_values"])
                for channel, version in new_versions.items()
            ],
        )
        ctx = self._context(config)
        if ctx:
            await ctx.save(put)
        else:
            with refusals():
                await self._stub.PutCheckpoint(
                    checkpoint_service_pb2.PutCheckpointRequest(
                        thread_id=configurable["thread_id"], checkpoint=put
                    ),
                    metadata=traceparent(),
                )
        return {
            "configurable": {
                "thread_id": configurable["thread_id"],
                "checkpoint_ns": put.checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    @override
    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        """Save a task's writes, over the run's dispatch stream inside a run"""
        configurable = config.get("configurable", {})
        put = write_pb2.PutWrites(
            checkpoint_ns=configurable.get("checkpoint_ns", ""),
            checkpoint_id=configurable["checkpoint_id"],
            task_id=task_id,
            task_path=task_path,
            writes=[
                write_pb2.Write(
                    idx=WRITES_IDX_MAP.get(channel, idx),
                    channel=channel,
                    type=kind,
                    value=value,
                )
                for idx, (channel, written) in enumerate(writes)
                for kind, value in [self.serde.dumps_typed(written)]
            ],
            replace=all(channel in WRITES_IDX_MAP for channel, _ in writes),
        )
        ctx = self._context(config)
        if ctx:
            await ctx.save(put)
        else:
            with refusals():
                await self._stub.PutWrites(
                    checkpoint_service_pb2.PutWritesRequest(
                        thread_id=configurable["thread_id"], writes=put
                    ),
                    metadata=traceparent(),
                )

    @override
    async def adelete_thread(self, thread_id: str) -> None:
        """Delete the thread's checkpoints and their writes"""
        with refusals():
            await self._stub.DeleteThreadCheckpoints(
                checkpoint_service_pb2.DeleteThreadCheckpointsRequest(
                    thread_id=thread_id
                ),
                metadata=traceparent(),
            )

    @override
    async def aget_delta_channel_history(
        self, *, config: RunnableConfig, channels: Sequence[str]
    ) -> Mapping[str, DeltaChannelHistory]:
        """Each channel's nearest stored value before the checkpoint, and its writes since"""
        if not channels:
            return {}
        configurable = config.get("configurable", {})
        with refusals():
            response = await self._stub.GetDeltaChannelHistory(
                checkpoint_service_pb2.GetDeltaChannelHistoryRequest(
                    thread_id=configurable["thread_id"],
                    checkpoint_ns=configurable.get("checkpoint_ns", ""),
                    checkpoint_id=get_checkpoint_id(config),
                    channels=channels,
                ),
                metadata=traceparent(),
            )
        histories: dict[str, DeltaChannelHistory] = {}
        for channel, stored in response.channels.items():
            history: DeltaChannelHistory = {
                "writes": [
                    (
                        write.task_id,
                        write.channel,
                        self.serde.loads_typed((write.type, write.value)),
                    )
                    for write in stored.writes
                ]
            }
            if stored.HasField("seed"):
                history["seed"] = self._load(stored.seed)
            histories[channel] = history
        return histories

    @override
    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        """The config's checkpoint, or the latest one, read on the runtime's event loop"""
        return self._on_loop(self.aget_tuple(config))

    @override
    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        """The checkpoints that match the config and filter, read on the runtime's event loop"""
        return iter(
            self._on_loop(
                _collect(self.alist(config, filter=filter, before=before, limit=limit))
            )
        )

    @override
    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        """Save the checkpoint on the runtime's event loop"""
        return self._on_loop(self.aput(config, checkpoint, metadata, new_versions))

    @override
    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        """Save a task's writes on the runtime's event loop"""
        self._on_loop(self.aput_writes(config, writes, task_id, task_path))

    @override
    def delete_thread(self, thread_id: str) -> None:
        """Delete the thread's checkpoints on the runtime's event loop"""
        self._on_loop(self.adelete_thread(thread_id))

    @override
    def get_delta_channel_history(
        self, *, config: RunnableConfig, channels: Sequence[str]
    ) -> Mapping[str, DeltaChannelHistory]:
        """Each channel's stored value and writes, read on the runtime's event loop"""
        return self._on_loop(
            self.aget_delta_channel_history(config=config, channels=channels)
        )

    @override
    def get_next_version(self, current: str | None, channel: None) -> str:
        """The next sortable version string, in the Postgres saver's format"""
        number = 0 if current is None else int(str(current).split(".")[0])
        return f"{number + 1:032}.{random.random():016}"
