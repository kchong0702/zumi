import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from e2b import ALL_TRAFFIC, AsyncSandbox, SandboxNetworkOpts
from langchain_e2b import AsyncE2BSandbox
from pydantic import SecretStr

from src.clients.errors import SandboxClosed
from src.core.config import HttpEgress, SandboxSettings, SocksEgress


class RunSandbox:
    def __init__(
        self,
        settings: SandboxSettings,
        template: str,
        api_key: SecretStr,
        run_id: str,
        serves_localhost: bool,
    ) -> None:
        """Holds run_id's sandbox from template, which starts on first use; one that
        serves localhost serves its loopback ports at its URLs as localhost"""
        self._settings = settings
        self._template = template
        self._api_key = api_key
        self._run_id = run_id
        self._serves_localhost = serves_localhost
        self._starting: asyncio.Task[AsyncSandbox] | None = None
        self._stopping: asyncio.Task[None] | None = None
        self._started_at = 0.0
        self._closed = False

    async def _create(self) -> AsyncSandbox:
        """Starts the sandbox; it reaches the internet only through the egress proxy,
        not at all without one, and its URLs need its token"""
        egress = self._settings.egress
        match egress:
            case SocksEgress():
                rules: SandboxNetworkOpts = {
                    "allow_out": ["*"],
                    "deny_out": [ALL_TRAFFIC],
                    "egress_proxy": {
                        "address": egress.address,
                        "username": egress.username,
                        "password": egress.password.get_secret_value(),
                        "tls": egress.tls,
                    },
                }
            case HttpEgress():
                rules = {
                    "allow_out": [egress.ip],
                    "deny_out": [ALL_TRAFFIC, "::/0"]
                    if ":" in egress.ip
                    else [ALL_TRAFFIC],
                }
            case None:
                rules = {"deny_out": [ALL_TRAFFIC]}
        if self._serves_localhost:
            rules["mask_request_host"] = "localhost:${PORT}"
        rules["expose_localhost_ports"] = self._serves_localhost
        sandbox = await AsyncSandbox.create(
            template=self._template,
            timeout=self._settings.timeout_s,
            metadata={"run_id": self._run_id},
            envs={
                name: str(egress.url)
                for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
            }
            if isinstance(egress, HttpEgress)
            else {},
            network={**rules, "allow_public_traffic": False},
            lifecycle={"on_timeout": "kill"},
            api_key=self._api_key.get_secret_value(),
            domain=self._settings.domain,
        )
        self._started_at = time.monotonic()
        return sandbox

    def _forget_failed(self, starting: asyncio.Task[AsyncSandbox]) -> None:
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
        return await asyncio.shield(self._starting)

    async def backend(self) -> AsyncE2BSandbox:
        """The run's sandbox as a deepagents sandbox backend, started on the first
        call"""
        return AsyncE2BSandbox(
            sandbox=await self.start(), timeout=self._settings.command_timeout_s
        )

    async def _stop(self, starting: asyncio.Task[AsyncSandbox]) -> None:
        """Kills the sandbox once starting has started it, and logs how long it ran"""
        log = structlog.stdlib.get_logger().bind(template=self._template)
        try:
            sandbox = await starting
        except Exception as error:
            log.error("sandbox start failed", exc_info=error)
            return
        log = log.bind(
            sandbox_id=sandbox.sandbox_id,
            seconds=round(time.monotonic() - self._started_at, 3),
        )
        try:
            await sandbox.kill()
        except Exception as error:
            log.error(
                "sandbox stop failed, E2B stops it at its timeout", exc_info=error
            )
            return
        log.info("sandbox stopped")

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
    run_id: str,
    serves_localhost: bool = False,
) -> AsyncIterator[RunSandbox]:
    """Yields run_id's sandbox from template, which starts on first use and stops on
    exit"""
    sandbox = RunSandbox(settings, template, api_key, run_id, serves_localhost)
    try:
        yield sandbox
    finally:
        await sandbox.stop()
