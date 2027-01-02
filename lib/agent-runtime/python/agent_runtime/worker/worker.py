import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, closing
from datetime import timedelta

import grpc

from agent_runtime.generated.worker.v1 import worker_service_pb2_grpc
from agent_runtime.schemas import RunRead
from agent_runtime.worker.context import RunContext
from agent_runtime.worker.dispatch import Dispatch
from agent_runtime.worker.ended_runs import handle_ended_runs
from agent_runtime.worker.execution import execute
from agent_runtime.worker.handler import RunHandler

logger = logging.getLogger(__name__)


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
        """Run runs and handle their ends while the block runs, then drain"""
        ended_runs = asyncio.create_task(
            handle_ended_runs(
                self._stub, list(self._handlers), self._on_end, self._end_concurrency
            )
        )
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
            ended_runs.cancel()
            await asyncio.wait([ended_runs])

    async def _slot(self) -> None:
        """Hold one run at a time until the worker drains"""
        while not self._draining.is_set():
            try:
                with closing(Dispatch(self._stub, self._max_message_size)) as dispatch:
                    acquired = await dispatch.acquire(
                        list(self._handlers), self._draining
                    )
                    if acquired is not None:
                        ctx = RunContext(acquired, dispatch, self._draining)
                        await execute(self._handlers[ctx.run.graph_id], ctx, dispatch)
            except Exception:
                logger.exception("a dispatch stream failed")
                await asyncio.sleep(1)
