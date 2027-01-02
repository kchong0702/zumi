import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from uuid import UUID

import grpc
from google.protobuf.duration_pb2 import Duration

from agent_runtime.generated.worker.v1 import (
    worker_service_pb2,
    worker_service_pb2_grpc,
)
from agent_runtime.schemas import RunRead

logger = logging.getLogger(__name__)


async def _acknowledge(
    stub: "worker_service_pb2_grpc.WorkerServiceAsyncStub", run_ids: Sequence[UUID]
) -> None:
    """Tell the runtime the ended runs are handled"""
    await stub.AcknowledgeEndedRuns(
        worker_service_pb2.AcknowledgeEndedRunsRequest(
            run_ids=[str(run_id) for run_id in run_ids]
        )
    )


async def _handle(
    stub: "worker_service_pb2_grpc.WorkerServiceAsyncStub",
    on_end: Callable[[RunRead], Awaitable[None]],
    run: RunRead,
    ack_deadline: timedelta,
) -> None:
    """Run on_end for the run and acknowledge it, leaving a failure to the runtime's retry"""
    try:
        async with asyncio.timeout(0.8 * ack_deadline.total_seconds()):
            await on_end(run)
        await _acknowledge(stub, [run.run_id])
    except Exception:
        logger.exception("the end of run %s failed; the runtime retries it", run.run_id)


async def handle_ended_runs(
    stub: "worker_service_pb2_grpc.WorkerServiceAsyncStub",
    graph_ids: Sequence[str],
    on_end: Callable[[RunRead], Awaitable[None]] | None,
    concurrency: int,
) -> None:
    """Pull the graphs' ended runs and run on_end for each, until cancelled"""
    running: set[asyncio.Task[None]] = set()
    try:
        while True:
            if len(running) == concurrency:
                await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                continue
            try:
                response = await stub.PullEndedRuns(
                    worker_service_pb2.PullEndedRunsRequest(
                        graph_ids=graph_ids,
                        limit=concurrency - len(running),
                        wait=Duration(seconds=30),
                    )
                )
                runs = [RunRead.from_proto(run) for run in response.runs]
                if runs and on_end is None:
                    await _acknowledge(stub, [run.run_id for run in runs])
            except grpc.aio.AioRpcError as error:
                logger.warning("pulling ended runs failed: %s", error.details())
                await asyncio.sleep(1)
                continue
            if on_end is None:
                continue
            for run in runs:
                task = asyncio.create_task(
                    _handle(stub, on_end, run, response.ack_deadline.ToTimedelta())
                )
                running.add(task)
                task.add_done_callback(running.discard)
    finally:
        for task in running:
            task.cancel()
