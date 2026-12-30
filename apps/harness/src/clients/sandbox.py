import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import NamedTuple
from uuid import UUID

import structlog
from e2b import ALL_TRAFFIC, AsyncSandbox, SandboxNetworkOpts
from langchain_e2b import AsyncE2BSandbox
from pydantic import SecretStr

from src.clients.errors import SandboxClosed
from src.core.config import SandboxSettings

PRIVATE_RANGES = [
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "224.0.0.0/3",
    "::/127",
    "::ffff:0:0/96",
    "64:ff9b::/96",
    "100::/64",
    "2001::/32",
    "2002::/16",
    "fc00::/7",
    "fe80::/10",
    "ff00::/8",
]
"""The private, internal and reserved address ranges a sandbox never reaches"""

type BillSandbox = Callable[[float, int, int], Awaitable[None]]
"""Counts what a sandbox that stopped costs, from the seconds it ran, its vCPUs and its
MiB of memory"""


class _Started(NamedTuple):
    sandbox: AsyncSandbox
    """The sandbox, ready to use"""

    size: asyncio.Task[tuple[int, int]]
    """The question to E2B for its vCPUs and MiB of memory"""


class RunSandbox:
    def __init__(
        self,
        settings: SandboxSettings,
        template: str,
        api_key: SecretStr,
        run_id: UUID,
        bill: BillSandbox,
        serves_localhost: bool,
    ) -> None:
        """Holds run_id's sandbox from template, which starts on first use and which
        bill counts once it stops; one that serves localhost serves its loopback ports
        at its URLs as localhost"""
        self._settings = settings
        self._template = template
        self._api_key = api_key
        self._run_id = run_id
        self._bill = bill
        self._serves_localhost = serves_localhost
        self._starting: asyncio.Task[_Started] | None = None
        self._stopping: asyncio.Task[None] | None = None
        self._started_at = 0.0
        self._closed = False

    async def _size(self, sandbox: AsyncSandbox) -> tuple[int, int]:
        """The vCPUs and MiB of memory E2B says sandbox has, else those its template is
        built with, logged as an estimate"""
        try:
            info = await sandbox.get_info()
        except Exception as error:
            log = structlog.stdlib.get_logger().bind(template=self._template)
            log.error("a sandbox's cost is an estimate", exc_info=error)
            lean = self._template == self._settings.lean_template
            return 2, self._settings.lean_memory_mb if lean else 512
        return info.cpu_count, info.memory_mb

    async def _create(self) -> _Started:
        """Starts the sandbox, which reaches only public addresses with [sandbox]
        internet and nothing without it, and whose URLs need its token, and asks for its
        size without waiting for the answer"""
        rules: SandboxNetworkOpts = {
            "deny_out": PRIVATE_RANGES if self._settings.internet else [ALL_TRAFFIC]
        }
        if self._serves_localhost:
            rules["mask_request_host"] = "localhost:${PORT}"
        rules["expose_localhost_ports"] = self._serves_localhost
        self._started_at = time.monotonic()
        sandbox = await AsyncSandbox.create(
            template=self._template,
            timeout=self._settings.timeout_s,
            metadata={"run_id": str(self._run_id)},
            network={**rules, "allow_public_traffic": False},
            lifecycle={"on_timeout": "kill"},
            api_key=self._api_key.get_secret_value(),
            domain=self._settings.domain,
        )
        return _Started(sandbox, asyncio.create_task(self._size(sandbox)))

    def _forget_failed(self, starting: asyncio.Task[_Started]) -> None:
        """Forgets a start that failed, so the next start tries again"""
        failed = not starting.cancelled() and starting.exception() is not None
        if failed and self._starting is starting:
            self._starting = None

    async def start(self) -> AsyncSandbox:
        """The run's sandbox, started on the first call; a cancelled caller leaves it
        starting, so stop still finds it, a start that fails is forgotten even when
        no caller was waiting, so the next call starts again, and a stopped sandbox
        raises SandboxClosed"""
        if self._closed:
            raise SandboxClosed()
        if self._starting is None:
            self._starting = asyncio.create_task(self._create())
            self._starting.add_done_callback(self._forget_failed)
        return (await asyncio.shield(self._starting)).sandbox

    async def backend(self) -> AsyncE2BSandbox:
        """The run's sandbox as a deepagents sandbox backend, started on the first
        call"""
        return AsyncE2BSandbox(
            sandbox=await self.start(), timeout=self._settings.command_timeout_s
        )

    async def _stop(self, starting: asyncio.Task[_Started]) -> None:
        """Kills the sandbox once starting has started it, and logs and bills how long
        it ran, its whole timeout when it can't be killed"""
        log = structlog.stdlib.get_logger().bind(template=self._template)
        try:
            sandbox, size = await starting
        except Exception as error:
            log.error("sandbox start failed", exc_info=error)
            return
        log = log.bind(sandbox_id=sandbox.sandbox_id)
        seconds = float(self._settings.timeout_s)
        try:
            await sandbox.kill()
        except Exception as error:
            log.error(
                "sandbox stop failed, E2B stops it at its timeout", exc_info=error
            )
        else:
            seconds = min(seconds, time.monotonic() - self._started_at)
            log.info("sandbox stopped", seconds=round(seconds, 3))
        await self._bill(seconds, *await size)

    async def stop(self) -> None:
        """Stops the sandbox for good, even while it is still starting; a cancel while
        it stops leaves it stopping"""
        self._closed = True
        starting, self._starting = self._starting, None
        if starting is not None:
            self._stopping = asyncio.create_task(self._stop(starting))
            await asyncio.shield(self._stopping)


@asynccontextmanager
async def open_sandbox(
    settings: SandboxSettings,
    template: str,
    api_key: SecretStr,
    run_id: UUID,
    bill: BillSandbox,
    serves_localhost: bool = False,
    stops: list[asyncio.Task[None]] | None = None,
) -> AsyncIterator[RunSandbox]:
    """Yields run_id's sandbox from template, which starts on first use, stops on exit
    and is then billed; with stops, the exit adds its stop there instead of waiting"""
    sandbox = RunSandbox(settings, template, api_key, run_id, bill, serves_localhost)
    try:
        yield sandbox
    finally:
        if stops is None:
            await sandbox.stop()
        else:
            stops.append(asyncio.create_task(sandbox.stop()))
