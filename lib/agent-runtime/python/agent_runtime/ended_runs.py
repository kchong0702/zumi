import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import UUID

import grpc
from google.protobuf.duration_pb2 import Duration

from agent_runtime.generated.run.v1 import run_service_pb2, run_service_pb2_grpc
from agent_runtime.schemas import RunRead
from agent_runtime.worker import GraphHandler

logger = logging.getLogger(__name__)


async def _acknowledge(
    stub: "run_service_pb2_grpc.RunServiceAsyncStub", run_ids: Sequence[UUID]
) -> None:
    """Tell the runtime the runs' ends are handled"""
    await stub.AcknowledgeEndedRuns(
        run_service_pb2.AcknowledgeEndedRunsRequest(
            run_ids=[str(run_id) for run_id in run_ids]
        )
    )


async def _end(
    stub: "run_service_pb2_grpc.RunServiceAsyncStub",
    on_end: Callable[[RunRead], Awaitable[None]],
    run: RunRead,
    retry_after: timedelta,
) -> None:
    """Run the end hook for the run and acknowledge it, leaving a failure to the runtime's retry"""
    try:
        async with asyncio.timeout(0.8 * retry_after.total_seconds()):
            await on_end(run)
        await _acknowledge(stub, [run.run_id])
    except Exception:
        logger.exception("the end of run %s failed; the runtime retries it", run.run_id)


async def _pull(
    stub: "run_service_pb2_grpc.RunServiceAsyncStub",
    handlers: Mapping[str, GraphHandler],
    concurrency: int,
) -> None:
    """Pull ended runs of the handlers' graphs and run their end hooks"""
    running: set[asyncio.Task[None]] = set()
    try:
        while True:
            if len(running) == concurrency:
                await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                continue
            try:
                response = await stub.PullEndedRuns(
                    run_service_pb2.PullEndedRunsRequest(
                        graph_ids=list(handlers),
                        limit=concurrency - len(running),
                        wait=Duration(seconds=30),
                    )
                )
                runs = [RunRead.from_proto(run) for run in response.runs]
                unhooked = [
                    run.run_id for run in runs if not handlers[run.graph_id].on_end
                ]
                if unhooked:
                    await _acknowledge(stub, unhooked)
            except grpc.aio.AioRpcError as error:
                logger.warning("pulling ended runs failed: %s", error.details())
                await asyncio.sleep(1)
                continue
            for run in runs:
                on_end = handlers[run.graph_id].on_end
                if on_end:
                    task = asyncio.create_task(
                        _end(stub, on_end, run, response.retry_after.ToTimedelta())
                    )
                    running.add(task)
                    task.add_done_callback(running.discard)
    finally:
        for task in running:
            task.cancel()


@asynccontextmanager
async def serve_ended_runs(
    channel: grpc.aio.Channel, handlers: Mapping[str, GraphHandler], *, concurrency: int
) -> AsyncIterator[None]:
    """Run the handlers' end hooks while the block runs, at most concurrency at a time"""
    task = asyncio.create_task(
        _pull(run_service_pb2_grpc.RunServiceStub(channel), handlers, concurrency)
    )
    try:
        yield
    finally:
        task.cancel()
        await asyncio.wait([task])
