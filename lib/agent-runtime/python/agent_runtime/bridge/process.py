import asyncio
import os
import sys
import tempfile
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import grpc
from grpc_health.v1 import health_pb2

from agent_runtime.bridge.binary import find_agent_runtime_bin
from agent_runtime.config import RuntimeSettings
from agent_runtime.errors import RuntimeStartError


def runtime_environment(settings: RuntimeSettings) -> dict[str, str]:
    """The AGENT_RUNTIME_ variables that give the runtime these settings"""
    observability = settings.observability.model_dump(mode="json", exclude_none=True)
    values = {
        "database.url": settings.database_url.get_secret_value(),
        "server.max_message_size": settings.max_message_size,
        **(
            {"database.schema_name": settings.schema_name}
            if settings.schema_name
            else {}
        ),
        **{f"observability.{key}": value for key, value in observability.items()},
        **settings.overrides,
    }
    return {
        f"AGENT_RUNTIME_{key.upper().replace('.', '__')}": str(value).lower()
        if isinstance(value, bool)
        else str(value)
        for key, value in values.items()
    }


def open_channel(socket: Path, max_message_size: int) -> grpc.aio.Channel:
    """A channel to the runtime on the socket"""
    return grpc.aio.insecure_channel(
        f"unix://{socket}",
        options=[
            ("grpc.default_authority", "localhost"),
            ("grpc.max_send_message_length", max_message_size),
            ("grpc.max_receive_message_length", max_message_size),
        ],
    )


async def _forward(stderr: asyncio.StreamReader, last: deque[str]) -> None:
    """Copy the runtime's log lines to this process's stderr, keeping the last one"""
    while True:
        try:
            line = await stderr.readline()
        except ValueError:
            continue
        if not line:
            return
        text = line.decode(errors="replace")
        sys.stderr.write(text)
        if text.strip():
            last.append(text.strip())


async def _serving(socket: Path) -> bool:
    """Whether the runtime on the socket reports SERVING"""
    async with open_channel(socket, 1024) as channel:
        check = channel.unary_unary(
            "/grpc.health.v1.Health/Check",
            request_serializer=health_pb2.HealthCheckRequest.SerializeToString,
            response_deserializer=health_pb2.HealthCheckResponse.FromString,
        )
        try:
            response = await check(health_pb2.HealthCheckRequest(), timeout=1)
        except grpc.aio.AioRpcError:
            return False
    return response.status == health_pb2.HealthCheckResponse.SERVING


async def _wait_until_serving(
    socket: Path, exited: asyncio.Task[int], start_timeout: timedelta, last: deque[str]
) -> None:
    """Return once the runtime reports SERVING, or raise why it did not"""
    try:
        async with asyncio.timeout(start_timeout.total_seconds()):
            while not await _serving(socket):
                await asyncio.wait([exited], timeout=0.1)
                if exited.done():
                    raise RuntimeStartError(
                        f"agent-runtime exited with code {exited.result()}: "
                        f"{last[0] if last else 'it wrote nothing'}"
                    )
    except TimeoutError:
        raise RuntimeStartError(
            f"agent-runtime did not report SERVING within {start_timeout}: "
            f"{last[0] if last else 'it wrote nothing'}"
        ) from None


@asynccontextmanager
async def spawn(
    settings: RuntimeSettings,
) -> AsyncIterator[tuple[Path, asyncio.Task[int]]]:
    """Run the runtime while the block runs, giving its socket and a task for its exit"""
    with tempfile.TemporaryDirectory(prefix="agent-runtime-") as directory:
        socket = Path(directory) / "rt.sock"
        process = await asyncio.create_subprocess_exec(
            find_agent_runtime_bin(),
            "serve",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env={
                **os.environ,
                **runtime_environment(settings),
                "AGENT_RUNTIME_SERVER__SOCKET": str(socket),
                "AGENT_RUNTIME_SERVER__EXIT_WITH_PARENT": "true",
            },
            cwd=directory,
            start_new_session=True,
            limit=1024 * 1024,
        )
        assert process.stdin is not None and process.stderr is not None
        last: deque[str] = deque(maxlen=1)
        forwarding = asyncio.create_task(_forward(process.stderr, last))
        exited = asyncio.create_task(process.wait())
        try:
            await _wait_until_serving(socket, exited, settings.start_timeout, last)
            yield socket, exited
        finally:
            process.stdin.close()
            await asyncio.wait([exited], timeout=settings.stop_timeout.total_seconds())
            if not exited.done():
                process.kill()
                await exited
            await forwarding
