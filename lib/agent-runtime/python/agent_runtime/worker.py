import asyncio
import logging
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import KW_ONLY, dataclass
from datetime import timedelta
from uuid import UUID

import grpc

from agent_runtime.enums import CancelReason
from agent_runtime.errors import (
    LeaseLost,
    PayloadTooLarge,
    RunDrained,
    RunFailed,
    RunInterrupted,
)
from agent_runtime.generated import (
    checkpoint_pb2,
    event_pb2,
    run_pb2,
    worker_service_pb2,
    worker_service_pb2_grpc,
    write_pb2,
)
from agent_runtime.schemas import RunRead, TakenRunRead

logger = logging.getLogger(__name__)

type LeaseCall = grpc.aio.StreamStreamCall[
    worker_service_pb2.LeaseRequest, worker_service_pb2.LeaseResponse
]


class _Lease:
    def __init__(self, max_message_size: int) -> None:
        """Queue a leased run's frames for its writer and match the core's answers to them"""
        self.max_message_size = max_message_size
        self.frames: asyncio.Queue[worker_service_pb2.LeaseRequest] = asyncio.Queue(64)
        self.answers: deque[asyncio.Future[worker_service_pb2.LeaseResponse]] = deque()
        self.lost = False
        self.cancel_reason: CancelReason | None = None

    async def send(self, request: worker_service_pb2.LeaseRequest) -> None:
        """Queue the frame after every frame sent before it"""
        self._check(request)
        await self.frames.put(request)

    async def ask(
        self, request: worker_service_pb2.LeaseRequest
    ) -> worker_service_pb2.LeaseResponse:
        """Queue the frame and wait for the core's answer to it"""
        self._check(request)
        await self.frames.put(request)
        if self.lost:
            raise LeaseLost("the run's lease is gone")
        answer = asyncio.get_running_loop().create_future()
        self.answers.append(answer)
        return await answer

    def _check(self, request: worker_service_pb2.LeaseRequest) -> None:
        """Refuse the frame when it is too large or the lease is gone"""
        if request.ByteSize() > self.max_message_size:
            raise PayloadTooLarge(
                f"the frame is {request.ByteSize()} bytes, over the limit of "
                f"{self.max_message_size}"
            )
        if self.lost:
            raise LeaseLost("the run's lease is gone")


class RunContext:
    def __init__(
        self,
        leased: worker_service_pb2.LeaseResponse.Leased,
        lease: _Lease,
        draining: asyncio.Event,
    ) -> None:
        """Give a handler its leased run"""
        self.run = RunRead.from_proto(leased.run)
        self.input = leased.input
        self.resuming = leased.resuming
        self.steered = [TakenRunRead.from_proto(run) for run in leased.steered]
        self.draining = draining
        self._lease = lease

    async def emit(self, type: str, payload: bytes) -> None:
        """Add an event to the run's stream"""
        event = event_pb2.Event(type=type, payload=payload)
        await self._lease.send(
            worker_service_pb2.LeaseRequest(
                events=worker_service_pb2.LeaseRequest.Events(events=[event])
            )
        )

    async def take_steers(self) -> list[TakenRunRead]:
        """Take the input of the steer runs queued on the run's thread"""
        response = await self._lease.ask(
            worker_service_pb2.LeaseRequest(
                take_steers=worker_service_pb2.LeaseRequest.TakeSteers()
            )
        )
        return [TakenRunRead.from_proto(run) for run in response.steers.runs]

    async def save(
        self, frame: checkpoint_pb2.PutCheckpoint | write_pb2.PutWrites
    ) -> None:
        """Save a checkpoint or its writes with the events emitted before it"""
        if isinstance(frame, checkpoint_pb2.PutCheckpoint):
            await self._lease.ask(worker_service_pb2.LeaseRequest(put_checkpoint=frame))
        else:
            await self._lease.ask(worker_service_pb2.LeaseRequest(put_writes=frame))


@dataclass(frozen=True)
class GraphHandler:
    run: Callable[[RunContext], Awaitable[bytes | None]]
    """Runs a leased run and returns its result"""

    _: KW_ONLY

    on_end: Callable[[RunRead], Awaitable[None]] | None = None
    """Runs after each run of the graph ends, and again until it succeeds"""

    timeout: timedelta = timedelta(hours=1)
    """How long one attempt may run before it ends as an error with code timeout"""

    retry_on: tuple[type[Exception], ...] = ()
    """The errors that put the run back in the queue for another attempt"""


_leases: dict[UUID, RunContext] = {}


def find_lease(run_id: UUID) -> RunContext | None:
    """The context of the run if this process holds its lease"""
    return _leases.get(run_id)


def _finish(
    status: run_pb2.RunStatus,
    *,
    error_code: str | None = None,
    error: str | None = None,
    result: bytes | None = None,
) -> worker_service_pb2.LeaseRequest:
    """The frame that ends the lease with the status"""
    return worker_service_pb2.LeaseRequest(
        finish=worker_service_pb2.LeaseRequest.Finish(
            status=status, error_code=error_code, error=error, result=result
        )
    )


async def _run(
    handler: GraphHandler, ctx: RunContext
) -> worker_service_pb2.LeaseRequest:
    """Run the handler and return the frame that ends the lease"""
    timeout = asyncio.timeout(handler.timeout.total_seconds())
    try:
        async with timeout:
            result = await handler.run(ctx)
    except RunInterrupted as interrupted:
        return _finish(run_pb2.RUN_STATUS_INTERRUPTED, result=interrupted.result)
    except RunFailed as failed:
        return _finish(
            run_pb2.RUN_STATUS_ERROR,
            error_code=failed.code,
            error=failed.message,
            result=failed.result,
        )
    except RunDrained:
        return worker_service_pb2.LeaseRequest(
            requeue=worker_service_pb2.LeaseRequest.Requeue()
        )
    except Exception as error:
        if timeout.expired():
            return _finish(run_pb2.RUN_STATUS_ERROR, error_code="timeout")
        if isinstance(error, handler.retry_on):
            logger.warning(
                "run %s failed and goes back to the queue",
                ctx.run.run_id,
                exc_info=True,
            )
            return worker_service_pb2.LeaseRequest(
                retry=worker_service_pb2.LeaseRequest.Retry()
            )
        logger.exception("run %s failed", ctx.run.run_id)
        return _finish(run_pb2.RUN_STATUS_ERROR, error_code="unhandled")
    return _finish(run_pb2.RUN_STATUS_SUCCESS, result=result)


async def _write(call: LeaseCall, lease: _Lease) -> None:
    """Write the lease's queued frames in order until its stream is gone"""
    try:
        while True:
            await call.write(await lease.frames.get())
    except (grpc.aio.AioRpcError, asyncio.InvalidStateError):
        pass


async def _read(
    responses: AsyncIterator[worker_service_pb2.LeaseResponse],
    lease: _Lease,
    task: asyncio.Task[worker_service_pb2.LeaseRequest],
) -> None:
    """Answer the lease's saves and steers, cancel its handler, and return at Done"""
    try:
        async for response in responses:
            match response.WhichOneof("frame"):
                case "saved" | "steers":
                    answer = lease.answers.popleft()
                    if not answer.done():
                        answer.set_result(response)
                case "cancel":
                    lease.cancel_reason = CancelReason(
                        run_pb2.CancelReason.Name(response.cancel.reason)
                        .removeprefix("CANCEL_REASON_")
                        .lower()
                    )
                    task.cancel()
                case "done":
                    return
                case _:
                    break
    except grpc.aio.AioRpcError as error:
        logger.warning("a lease stream broke: %s", error.details())
    finally:
        lease.lost = True
        for answer in lease.answers:
            if not answer.done():
                answer.set_exception(LeaseLost("the run's lease is gone"))
        task.cancel()


async def _end(
    task: asyncio.Task[worker_service_pb2.LeaseRequest], lease: _Lease
) -> worker_service_pb2.LeaseRequest | None:
    """The frame that ends the lease once the handler is done, or None when it is lost"""
    await asyncio.wait([task])
    if lease.lost:
        return None
    if not task.cancelled():
        return task.result()
    if lease.cancel_reason is not None:
        return _finish(run_pb2.RUN_STATUS_CANCELLED)
    logger.error("a run's handler was cancelled without a Cancel from the runtime")
    return _finish(run_pb2.RUN_STATUS_ERROR, error_code="unhandled")


class Worker:
    def __init__(
        self,
        channel: grpc.aio.Channel,
        handlers: Mapping[str, GraphHandler],
        *,
        concurrency: int,
        shutdown_grace: timedelta,
        max_message_size: int,
    ) -> None:
        """Run the handlers' graphs, at most concurrency runs at a time"""
        self._stub = worker_service_pb2_grpc.WorkerServiceStub(channel)
        self._handlers = handlers
        self._concurrency = concurrency
        self._shutdown_grace = shutdown_grace
        self._max_message_size = max_message_size
        self._draining = asyncio.Event()

    @asynccontextmanager
    async def serve(self) -> AsyncIterator[None]:
        """Lease and run runs while the block runs, then drain"""
        slots = [asyncio.create_task(self._slot()) for _ in range(self._concurrency)]
        try:
            yield
        finally:
            self._draining.set()
            _, unfinished = await asyncio.wait(
                slots, timeout=self._shutdown_grace.total_seconds()
            )
            for slot in unfinished:
                slot.cancel()
            await asyncio.wait(slots)

    async def _slot(self) -> None:
        """Hold one lease at a time until the worker drains"""
        while not self._draining.is_set():
            try:
                await self._lease()
            except Exception:
                logger.exception("a lease stream failed")
                await asyncio.sleep(1)

    async def _lease(self) -> None:
        """Open a lease stream, wait for a run and hold its lease to the end"""
        call = self._stub.Lease()
        responses = aiter(call)
        try:
            await call.write(
                worker_service_pb2.LeaseRequest(
                    acquire=worker_service_pb2.LeaseRequest.Acquire(
                        graph_ids=list(self._handlers)
                    )
                )
            )
            response = await self._wait_for_lease(call, responses)
            if response is None or response.WhichOneof("frame") != "leased":
                return
            if self._draining.is_set():
                await call.write(
                    worker_service_pb2.LeaseRequest(
                        requeue=worker_service_pb2.LeaseRequest.Requeue()
                    )
                )
                async for _ in responses:
                    pass
                return
            await self._hold(call, responses, response.leased)
        finally:
            call.cancel()

    async def _wait_for_lease(
        self,
        call: LeaseCall,
        responses: AsyncIterator[worker_service_pb2.LeaseResponse],
    ) -> worker_service_pb2.LeaseResponse | None:
        """The core's first answer, Leased or Stopped, asking it to stop once draining"""
        read = asyncio.ensure_future(anext(responses, None))
        draining = asyncio.ensure_future(self._draining.wait())
        try:
            await asyncio.wait([read, draining], return_when=asyncio.FIRST_COMPLETED)
            if not read.done():
                await call.write(
                    worker_service_pb2.LeaseRequest(
                        stop=worker_service_pb2.LeaseRequest.Stop()
                    )
                )
            return await read
        finally:
            read.cancel()
            draining.cancel()

    async def _hold(
        self,
        call: LeaseCall,
        responses: AsyncIterator[worker_service_pb2.LeaseResponse],
        leased: worker_service_pb2.LeaseResponse.Leased,
    ) -> None:
        """Run the leased run's handler and end its lease"""
        lease = _Lease(self._max_message_size)
        ctx = RunContext(leased, lease, self._draining)
        _leases[ctx.run.run_id] = ctx
        task = asyncio.create_task(_run(self._handlers[ctx.run.graph_id], ctx))
        writer = asyncio.create_task(_write(call, lease))
        reader = asyncio.create_task(_read(responses, lease, task))
        try:
            end = await _end(task, lease)
            if end is not None:
                await lease.send(end)
                await reader
        except LeaseLost:
            pass
        finally:
            task.cancel()
            writer.cancel()
            reader.cancel()
            if _leases.get(ctx.run.run_id) is ctx:
                del _leases[ctx.run.run_id]
