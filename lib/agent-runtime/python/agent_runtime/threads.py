from uuid import UUID

import grpc

from agent_runtime.generated import threads_pb2, threads_pb2_grpc
from agent_runtime.rpc import refusals, traceparent
from agent_runtime.schemas import ThreadRead


class ThreadsClient:
    def __init__(self, channel: grpc.aio.Channel) -> None:
        """Call the runtime's Threads service over the channel"""
        self._stub = threads_pb2_grpc.ThreadsStub(channel)

    async def get(self, thread_id: UUID) -> ThreadRead:
        """The thread with the id"""
        with refusals():
            thread = await self._stub.Get(
                threads_pb2.GetThreadRequest(thread_id=str(thread_id)),
                metadata=traceparent(),
            )
        return ThreadRead.from_proto(thread)

    async def cancel(self, thread_id: UUID) -> ThreadRead:
        """Cancel the thread's active and queued runs"""
        with refusals():
            thread = await self._stub.Cancel(
                threads_pb2.CancelThreadRequest(thread_id=str(thread_id)),
                metadata=traceparent(),
            )
        return ThreadRead.from_proto(thread)

    async def release(self, thread_id: UUID, *, interrupted_by: UUID) -> ThreadRead:
        """Unpause the thread that waits for an answer to the run interrupted_by"""
        with refusals():
            thread = await self._stub.Release(
                threads_pb2.ReleaseThreadRequest(
                    thread_id=str(thread_id), interrupted_by=str(interrupted_by)
                ),
                metadata=traceparent(),
            )
        return ThreadRead.from_proto(thread)

    async def delete(self, thread_id: UUID) -> None:
        """Delete the thread and its checkpoints, ending its runs as cancelled"""
        with refusals():
            await self._stub.Delete(
                threads_pb2.DeleteThreadRequest(thread_id=str(thread_id)),
                metadata=traceparent(),
            )
