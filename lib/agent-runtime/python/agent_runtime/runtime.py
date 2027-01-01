import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Self

import grpc

from agent_runtime.client.runs import RunsClient
from agent_runtime.client.threads import ThreadsClient
from agent_runtime.config import RuntimeSettings
from agent_runtime.errors import RuntimeExited
from agent_runtime.process.process import spawn
from agent_runtime.rpc.channel import open_channel
from agent_runtime.schemas import RunRead
from agent_runtime.worker.handler import RunHandler
from agent_runtime.worker.worker import Worker


class AgentRuntime:
    def __init__(self, channel: grpc.aio.Channel, settings: RuntimeSettings) -> None:
        """Call the runtime over the channel"""
        self.channel = channel
        self.settings = settings
        self.runs = RunsClient(channel)
        self.threads = ThreadsClient(channel)

    @classmethod
    @asynccontextmanager
    async def start(cls, settings: RuntimeSettings) -> AsyncIterator[Self]:
        """Run the runtime while the block runs; RuntimeExited ends the block if it dies"""
        host = asyncio.current_task()
        assert host is not None
        exited_early = False

        def end_block(_: asyncio.Task[int]) -> None:
            nonlocal exited_early
            exited_early = True
            host.cancel()

        async with (
            spawn(settings) as (socket, exited),
            open_channel(socket, settings.max_message_size) as channel,
        ):
            exited.add_done_callback(end_block)
            try:
                yield cls(channel, settings)
            except asyncio.CancelledError:
                if not exited_early or host.uncancel() > 0:
                    raise
                raise RuntimeExited(
                    f"agent-runtime exited with code {exited.result()}"
                ) from None
            finally:
                exited.remove_done_callback(end_block)

    @asynccontextmanager
    async def worker(
        self,
        handlers: Mapping[str, RunHandler],
        *,
        on_end: Callable[[RunRead], Awaitable[None]] | None = None,
        concurrency: int = 10,
        shutdown_grace: timedelta = timedelta(seconds=25),
        end_concurrency: int = 4,
    ) -> AsyncIterator[None]:
        """Run the handlers' runs, and on_end after each ends until it succeeds, while
        the block runs, then drain"""
        if not handlers or concurrency < 1 or end_concurrency < 1:
            raise ValueError(
                "a worker needs a handler, a concurrency and an end_concurrency of 1 or more"
            )
        async with Worker(
            self.channel,
            handlers,
            on_end=on_end,
            concurrency=concurrency,
            end_concurrency=end_concurrency,
            shutdown_grace=shutdown_grace,
            max_message_size=self.settings.max_message_size,
        ).serve():
            yield
