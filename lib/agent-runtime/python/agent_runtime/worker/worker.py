import asyncio
import logging
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import KW_ONLY, dataclass
from datetime import timedelta
from uuid import UUID

import grpc
from google.protobuf.duration_pb2 import Duration

from agent_runtime.enums import CancelReason
from agent_runtime.errors import (
    PayloadTooLarge,
    RunDrained,
    RunFailed,
    RunInterrupted,
    RunLost,
)
from agent_runtime.generated.checkpoint.v1 import checkpoint_pb2, write_pb2
from agent_runtime.generated.run.v1 import event_pb2, run_pb2
from agent_runtime.generated.worker.v1 import (
    dispatch_pb2,
    worker_service_pb2,
    worker_service_pb2_grpc,
)
from agent_runtime.schemas import RunRead, TakenRunRead

logger = logging.getLogger(__name__)

type DispatchCall = grpc.aio.StreamStreamCall[
    worker_service_pb2.DispatchRequest, worker_service_pb2.DispatchResponse
]


class _Dispatch:
    def __init__(self, max_message_size: int) -> None:
        """Queue a run's messages for its writer and match the core's answers to them"""
        self.max_message_size = max_message_size
        self.requests: asyncio.Queue[worker_service_pb2.DispatchRequest] = (
            asyncio.Queue(64)
        )
        self.answers: deque[asyncio.Future[worker_service_pb2.DispatchResponse]] = (
            deque()
        )
        self.lost = False
        self.cancel_reason: CancelReason | None = None

    async def send(self, request: worker_service_pb2.DispatchRequest) -> None:
        """Queue the message after every message sent before it"""
        self._check(request)
        await self.requests.put(request)

    async def ask(
        self, request: worker_service_pb2.DispatchRequest
    ) -> worker_service_pb2.DispatchResponse:
        """Queue the message and wait for the core's answer to it"""
        self._check(request)
        await self.requests.put(request)
        if self.lost:
            raise RunLost("the run is no longer on this worker")
        answer = asyncio.get_running_loop().create_future()
        self.answers.append(answer)
        return await answer

    def _check(self, request: worker_service_pb2.DispatchRequest) -> None:
        """Refuse the message when it is too large or the run is lost"""
        if request.ByteSize() > self.max_message_size:
            raise PayloadTooLarge(
                f"the message is {request.ByteSize()} bytes, over the limit of "
                f"{self.max_message_size}"
            )
        if self.lost:
            raise RunLost("the run is no longer on this worker")


class RunContext:
    def __init__(
        self,
        acquired: dispatch_pb2.RunAcquired,
        dispatch: _Dispatch,
        draining: asyncio.Event,
    ) -> None:
        """Give a handler its run"""
        self.run = RunRead.from_proto(acquired.run)
        self.input = acquired.input
        self.resuming = acquired.resuming
        self.steered = [TakenRunRead.from_proto(run) for run in acquired.steered]
        self.draining = draining
        self._dispatch = dispatch

    async def emit(self, type: str, payload: bytes) -> None:
        """Add an event to the run's stream"""
        event = event_pb2.Event(type=type, payload=payload)
        await self._dispatch.send(
            worker_service_pb2.DispatchRequest(
                publish_events=dispatch_pb2.PublishEvents(events=[event])
            )
        )

    async def take_steers(self) -> list[TakenRunRead]:
        """Take the input of the steer runs queued on the run's thread"""
        response = await self._dispatch.ask(
            worker_service_pb2.DispatchRequest(take_steers=dispatch_pb2.TakeSteers())
        )
        return [TakenRunRead.from_proto(run) for run in response.steers_taken.runs]

    async def save(
        self, message: checkpoint_pb2.PutCheckpoint | write_pb2.PutWrites
    ) -> None:
        """Save a checkpoint or its writes with the events emitted before it"""
        if isinstance(message, checkpoint_pb2.PutCheckpoint):
            await self._dispatch.ask(
                worker_service_pb2.DispatchRequest(put_checkpoint=message)
            )
        else:
            await self._dispatch.ask(
                worker_service_pb2.DispatchRequest(put_writes=message)
            )


@dataclass(frozen=True)
class RunHandler:
    run: Callable[[RunContext], Awaitable[bytes | None]]
    """Runs a run and returns its result"""

    _: KW_ONLY

    timeout: timedelta = timedelta(hours=1)
    """How long one attempt may run before it ends as an error with code timeout"""


_contexts: dict[UUID, RunContext] = {}


def find_run(run_id: UUID) -> RunContext | None:
    """The context of the run if this process is running it"""
    return _contexts.get(run_id)


def _finish(
    status: run_pb2.RunStatus,
    *,
    error_code: str | None = None,
    error: str | None = None,
    result: bytes | None = None,
) -> dispatch_pb2.ReleaseRun:
    """The release that ends the run with the status"""
    return dispatch_pb2.ReleaseRun(
        finish=dispatch_pb2.Finish(
            status=status, error_code=error_code, error=error, result=result
        )
    )


async def _run(handler: RunHandler, ctx: RunContext) -> dispatch_pb2.ReleaseRun:
    """Run the handler and return the release its end calls for"""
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
        return dispatch_pb2.ReleaseRun(requeue=dispatch_pb2.Requeue())
    except Exception:
        if timeout.expired():
            return _finish(run_pb2.RUN_STATUS_ERROR, error_code="timeout")
        logger.exception("run %s failed", ctx.run.run_id)
        return _finish(run_pb2.RUN_STATUS_ERROR, error_code="unhandled")
    return _finish(run_pb2.RUN_STATUS_SUCCESS, result=result)


async def _write(call: DispatchCall, dispatch: _Dispatch) -> None:
    """Write the run's queued messages in order until its stream is gone"""
    try:
        while True:
            await call.write(await dispatch.requests.get())
    except (grpc.aio.AioRpcError, asyncio.InvalidStateError):
        pass


async def _read(
    responses: AsyncIterator[worker_service_pb2.DispatchResponse],
    dispatch: _Dispatch,
    task: asyncio.Task[dispatch_pb2.ReleaseRun],
) -> None:
    """Answer the run's saves and steers, cancel its handler, and return at RunReleased"""
    try:
        async for response in responses:
            match response.WhichOneof("message"):
                case "checkpoint_saved" | "writes_saved" | "steers_taken":
                    answer = dispatch.answers.popleft()
                    if not answer.done():
                        answer.set_result(response)
                case "cancel_requested":
                    dispatch.cancel_reason = CancelReason(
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
        dispatch.lost = True
        for answer in dispatch.answers:
            if not answer.done():
                answer.set_exception(RunLost("the run is no longer on this worker"))
        task.cancel()


async def _end(
    task: asyncio.Task[dispatch_pb2.ReleaseRun], dispatch: _Dispatch
) -> dispatch_pb2.ReleaseRun | None:
    """The run's release once its handler is done, or None when the run is lost"""
    await asyncio.wait([task])
    if dispatch.lost:
        return None
    if not task.cancelled():
        return task.result()
    if dispatch.cancel_reason is not None:
        return _finish(run_pb2.RUN_STATUS_CANCELLED)
    logger.error(
        "a run's handler was cancelled without a CancelRequested from the runtime"
    )
    return _finish(run_pb2.RUN_STATUS_ERROR, error_code="unhandled")


async def _acknowledge(
    stub: "worker_service_pb2_grpc.WorkerServiceAsyncStub", run_ids: Sequence[UUID]
) -> None:
    """Tell the runtime the ended runs are handled"""
    await stub.AcknowledgeEndedRuns(
        worker_service_pb2.AcknowledgeEndedRunsRequest(
            run_ids=[str(run_id) for run_id in run_ids]
        )
    )


async def _deliver_end(
    stub: "worker_service_pb2_grpc.WorkerServiceAsyncStub",
    on_end: Callable[[RunRead], Awaitable[None]],
    run: RunRead,
    ack_deadline: timedelta,
) -> None:
    """Run the end hook for the run and acknowledge it, leaving a failure to the runtime's retry"""
    try:
        async with asyncio.timeout(0.8 * ack_deadline.total_seconds()):
            await on_end(run)
        await _acknowledge(stub, [run.run_id])
    except Exception:
        logger.exception("the end of run %s failed; the runtime retries it", run.run_id)


class Worker:
    def __init__(
        self,
        channel: grpc.aio.Channel,
        handlers: Mapping[str, RunHandler],
        *,
        on_end: Callable[[RunRead], Awaitable[None]] | None,
        concurrency: int,
        end_concurrency: int,
        shutdown_grace: timedelta,
        max_message_size: int,
    ) -> None:
        """Run the handlers' graphs, at most concurrency runs at a time, and on_end
        after each of their runs ends, at most end_concurrency at a time"""
        self._stub = worker_service_pb2_grpc.WorkerServiceStub(channel)
        self._handlers = handlers
        self._on_end = on_end
        self._concurrency = concurrency
        self._end_concurrency = end_concurrency
        self._shutdown_grace = shutdown_grace
        self._max_message_size = max_message_size
        self._draining = asyncio.Event()

    @asynccontextmanager
    async def serve(self) -> AsyncIterator[None]:
        """Run runs and deliver their ends while the block runs, then drain"""
        ends = asyncio.create_task(self._pull_ended_runs())
        try:
            slots = [
                asyncio.create_task(self._slot()) for _ in range(self._concurrency)
            ]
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
        finally:
            ends.cancel()
            await asyncio.wait([ends])

    async def _pull_ended_runs(self) -> None:
        """Pull the ends of the handlers' runs and run on_end for each"""
        running: set[asyncio.Task[None]] = set()
        try:
            while True:
                if len(running) == self._end_concurrency:
                    await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                    continue
                try:
                    response = await self._stub.PullEndedRuns(
                        worker_service_pb2.PullEndedRunsRequest(
                            graph_ids=list(self._handlers),
                            limit=self._end_concurrency - len(running),
                            wait=Duration(seconds=30),
                        )
                    )
                    runs = [RunRead.from_proto(run) for run in response.runs]
                    if runs and self._on_end is None:
                        await _acknowledge(self._stub, [run.run_id for run in runs])
                except grpc.aio.AioRpcError as error:
                    logger.warning("pulling ended runs failed: %s", error.details())
                    await asyncio.sleep(1)
                    continue
                if self._on_end is None:
                    continue
                for run in runs:
                    task = asyncio.create_task(
                        _deliver_end(
                            self._stub,
                            self._on_end,
                            run,
                            response.ack_deadline.ToTimedelta(),
                        )
                    )
                    running.add(task)
                    task.add_done_callback(running.discard)
        finally:
            for task in running:
                task.cancel()

    async def _slot(self) -> None:
        """Hold one run at a time until the worker drains"""
        while not self._draining.is_set():
            try:
                await self._dispatch()
            except Exception:
                logger.exception("a dispatch stream failed")
                await asyncio.sleep(1)

    async def _dispatch(self) -> None:
        """Open a dispatch stream, wait for a run and hold it to the end"""
        call = self._stub.Dispatch()
        responses = aiter(call)
        try:
            await call.write(
                worker_service_pb2.DispatchRequest(
                    acquire_run=dispatch_pb2.AcquireRun(graph_ids=list(self._handlers))
                )
            )
            response = await self._wait_for_run(call, responses)
            if response is None or response.WhichOneof("message") != "run_acquired":
                return
            if self._draining.is_set():
                await call.write(
                    worker_service_pb2.DispatchRequest(
                        release_run=dispatch_pb2.ReleaseRun(
                            requeue=dispatch_pb2.Requeue()
                        )
                    )
                )
                async for _ in responses:
                    pass
                return
            await self._hold(call, responses, response.run_acquired)
        finally:
            call.cancel()

    async def _wait_for_run(
        self,
        call: DispatchCall,
        responses: AsyncIterator[worker_service_pb2.DispatchResponse],
    ) -> worker_service_pb2.DispatchResponse | None:
        """The core's first answer, sending StopWaiting once draining"""
        read = asyncio.ensure_future(anext(responses, None))
        draining = asyncio.ensure_future(self._draining.wait())
        try:
            await asyncio.wait([read, draining], return_when=asyncio.FIRST_COMPLETED)
            if not read.done():
                await call.write(
                    worker_service_pb2.DispatchRequest(
                        stop_waiting=dispatch_pb2.StopWaiting()
                    )
                )
            return await read
        finally:
            read.cancel()
            draining.cancel()

    async def _hold(
        self,
        call: DispatchCall,
        responses: AsyncIterator[worker_service_pb2.DispatchResponse],
        acquired: dispatch_pb2.RunAcquired,
    ) -> None:
        """Run the acquired run's handler and release the run"""
        dispatch = _Dispatch(self._max_message_size)
        ctx = RunContext(acquired, dispatch, self._draining)
        _contexts[ctx.run.run_id] = ctx
        task = asyncio.create_task(_run(self._handlers[ctx.run.graph_id], ctx))
        writer = asyncio.create_task(_write(call, dispatch))
        reader = asyncio.create_task(_read(responses, dispatch, task))
        try:
            release = await _end(task, dispatch)
            if release is not None:
                await dispatch.send(
                    worker_service_pb2.DispatchRequest(release_run=release)
                )
                await reader
        except RunLost:
            pass
        finally:
            task.cancel()
            writer.cancel()
            reader.cancel()
            if _contexts.get(ctx.run.run_id) is ctx:
                del _contexts[ctx.run.run_id]
