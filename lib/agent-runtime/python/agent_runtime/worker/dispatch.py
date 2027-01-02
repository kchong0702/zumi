import asyncio
import logging
from collections import deque
from collections.abc import Sequence

import grpc

from agent_runtime.enums import CancelReason
from agent_runtime.errors import PayloadTooLarge, RunLost
from agent_runtime.generated.run.v1 import run_pb2
from agent_runtime.generated.worker.v1 import (
    dispatch_pb2,
    worker_service_pb2,
    worker_service_pb2_grpc,
)

logger = logging.getLogger(__name__)


class Dispatch:
    def __init__(
        self,
        stub: "worker_service_pb2_grpc.WorkerServiceAsyncStub",
        max_message_size: int,
    ) -> None:
        """Open a stream for one run and match the core's answers to its messages"""
        self.lost = False
        self.cancel_reason: CancelReason | None = None
        self._max_message_size = max_message_size
        self._call = stub.Dispatch()
        self._responses = aiter(self._call)
        self._requests: asyncio.Queue[worker_service_pb2.DispatchRequest] = (
            asyncio.Queue(64)
        )
        self._answers: deque[asyncio.Future[worker_service_pb2.DispatchResponse]] = (
            deque()
        )

    async def _first_answer(
        self, draining: asyncio.Event
    ) -> worker_service_pb2.DispatchResponse | None:
        """The core's first answer, sending StopWaiting once draining"""
        read = asyncio.ensure_future(anext(self._responses, None))
        drained = asyncio.ensure_future(draining.wait())
        try:
            await asyncio.wait([read, drained], return_when=asyncio.FIRST_COMPLETED)
            if not read.done():
                await self._call.write(
                    worker_service_pb2.DispatchRequest(
                        stop_waiting=dispatch_pb2.StopWaiting()
                    )
                )
            return await read
        finally:
            read.cancel()
            drained.cancel()

    async def acquire(
        self, graph_ids: Sequence[str], draining: asyncio.Event
    ) -> dispatch_pb2.RunAcquired | None:
        """Wait for a run of the graphs, handing back one that arrives while draining"""
        await self._call.write(
            worker_service_pb2.DispatchRequest(
                acquire_run=dispatch_pb2.AcquireRun(graph_ids=graph_ids)
            )
        )
        response = await self._first_answer(draining)
        if response is None or response.WhichOneof("message") != "run_acquired":
            return None
        if not draining.is_set():
            return response.run_acquired
        await self._call.write(
            worker_service_pb2.DispatchRequest(
                release_run=dispatch_pb2.ReleaseRun(requeue=dispatch_pb2.Requeue())
            )
        )
        async for _ in self._responses:
            pass
        return None

    def _check(self, request: worker_service_pb2.DispatchRequest) -> None:
        """Refuse the message when it is too large or the run is lost"""
        if request.ByteSize() > self._max_message_size:
            raise PayloadTooLarge(
                f"the message is {request.ByteSize()} bytes, over the limit of "
                f"{self._max_message_size}"
            )
        if self.lost:
            raise RunLost("the run is no longer on this worker")

    async def send(self, request: worker_service_pb2.DispatchRequest) -> None:
        """Queue the message after every message sent before it"""
        self._check(request)
        await self._requests.put(request)

    async def ask(
        self, request: worker_service_pb2.DispatchRequest
    ) -> worker_service_pb2.DispatchResponse:
        """Queue the message and wait for the core's answer to it"""
        self._check(request)
        await self._requests.put(request)
        if self.lost:
            raise RunLost("the run is no longer on this worker")
        answer = asyncio.get_running_loop().create_future()
        self._answers.append(answer)
        return await answer

    async def write(self) -> None:
        """Write the queued messages in order until the stream is gone"""
        try:
            while True:
                await self._call.write(await self._requests.get())
        except (grpc.aio.AioRpcError, asyncio.InvalidStateError):
            pass

    async def read(self, task: asyncio.Task[dispatch_pb2.ReleaseRun]) -> None:
        """Answer the run's saves and steers, cancel its handler's task, and return at RunReleased"""
        try:
            async for response in self._responses:
                match response.WhichOneof("message"):
                    case "checkpoint_saved" | "writes_saved" | "steers_taken":
                        answer = self._answers.popleft()
                        if not answer.done():
                            answer.set_result(response)
                    case "cancel_requested":
                        self.cancel_reason = CancelReason(
                            run_pb2.CancelReason.Name(response.cancel_requested.reason)
                            .removeprefix("CANCEL_REASON_")
                            .lower()
                        )
                        task.cancel()
                    case "run_released":
                        return
                    case _:
                        break
        except grpc.aio.AioRpcError as error:
            logger.warning("a dispatch stream broke: %s", error.details())
        finally:
            self.lost = True
            for answer in self._answers:
                if not answer.done():
                    answer.set_exception(RunLost("the run is no longer on this worker"))
            task.cancel()

    def close(self) -> None:
        """End the stream"""
        self._call.cancel()
