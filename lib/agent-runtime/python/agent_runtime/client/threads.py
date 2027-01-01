from uuid import UUID

import grpc

from agent_runtime.generated.thread.v1 import (
    thread_service_pb2,
    thread_service_pb2_grpc,
)
from agent_runtime.rpc.errors import refusals
from agent_runtime.rpc.tracing import traceparent
from agent_runtime.schemas import ThreadRead


class ThreadsClient:
    def __init__(self, channel: grpc.aio.Channel) -> None:
        """Call the runtime's ThreadService over the channel"""
        self._stub = thread_service_pb2_grpc.ThreadServiceStub(channel)

    async def get(self, thread_id: UUID) -> ThreadRead:
        """The thread with the id"""
        with refusals():
            response = await self._stub.GetThread(
                thread_service_pb2.GetThreadRequest(thread_id=str(thread_id)),
                metadata=traceparent(),
            )
        return ThreadRead.from_proto(response.thread)

    async def cancel(self, thread_id: UUID) -> ThreadRead:
        """Cancel the thread's active and queued runs"""
        with refusals():
            response = await self._stub.CancelThread(
                thread_service_pb2.CancelThreadRequest(thread_id=str(thread_id)),
                metadata=traceparent(),
            )
        return ThreadRead.from_proto(response.thread)

    async def release(self, thread_id: UUID, *, interrupted_by: UUID) -> ThreadRead:
        """Unpause the thread that waits for an answer to the run interrupted_by"""
        with refusals():
            response = await self._stub.ReleaseThread(
                thread_service_pb2.ReleaseThreadRequest(
                    thread_id=str(thread_id), interrupted_by=str(interrupted_by)
                ),
                metadata=traceparent(),
            )
        return ThreadRead.from_proto(response.thread)

    async def delete(self, thread_id: UUID) -> None:
        """Delete the thread and its checkpoints, ending its runs as cancelled"""
        with refusals():
            await self._stub.DeleteThread(
                thread_service_pb2.DeleteThreadRequest(thread_id=str(thread_id)),
                metadata=traceparent(),
            )
