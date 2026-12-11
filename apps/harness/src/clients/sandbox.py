import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from e2b import ALL_TRAFFIC, AsyncSandbox, SandboxNetworkOpts
from langchain_e2b import AsyncE2BSandbox
from pydantic import SecretStr

from src.core.config import HttpEgress, SandboxSettings, SocksEgress

CreateSandbox = Callable[..., Awaitable[AsyncSandbox]]
"""Starts an E2B sandbox, as AsyncSandbox.create does"""


class RunSandbox:
    def __init__(
        self,
        settings: SandboxSettings,
        template: str,
        api_key: SecretStr,
        mask_request_host: str | None,
        create: CreateSandbox,
    ) -> None:
        """Holds one run's sandbox from template, which starts on first use"""
        self._settings = settings
        self._template = template
        self._api_key = api_key
        self._mask_request_host = mask_request_host
        self._create = create
        self._lock = asyncio.Lock()
        self._sandbox: AsyncSandbox | None = None
        self._started_at = 0.0

    async def start(self) -> AsyncSandbox:
        """The run's sandbox, started on the first call; it reaches the internet only
        through the egress proxy, not at all without one, and its URLs need its token"""
        async with self._lock:
            if self._sandbox is None:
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
                            },
                        }
                    case HttpEgress():
                        rules = {
                            "allow_out": [str(egress.url.host)],
                            "deny_out": [ALL_TRAFFIC],
                        }
                    case None:
                        rules = {"deny_out": [ALL_TRAFFIC]}
                if self._mask_request_host is not None:
                    rules["mask_request_host"] = self._mask_request_host
                self._sandbox = await self._create(
                    template=self._template,
                    timeout=self._settings.timeout_s,
                    envs={
                        name: str(egress.url)
                        for name in (
                            "HTTP_PROXY",
                            "HTTPS_PROXY",
                            "http_proxy",
                            "https_proxy",
                        )
                    }
                    if isinstance(egress, HttpEgress)
                    else {},
                    network={**rules, "allow_public_traffic": False},
                    api_key=self._api_key.get_secret_value(),
                    domain=self._settings.domain,
                )
                self._started_at = time.monotonic()
            return self._sandbox

    async def backend(self) -> AsyncE2BSandbox:
        """The run's sandbox as a deepagents sandbox backend, started on the first
        call"""
        return AsyncE2BSandbox(
            sandbox=await self.start(), timeout=self._settings.command_timeout_s
        )

    async def stop(self) -> None:
        """Stops the sandbox when it started, and logs how long it ran"""
        if self._sandbox is None:
            return
        sandbox, self._sandbox = self._sandbox, None
        log = structlog.stdlib.get_logger().bind(
            sandbox_id=sandbox.sandbox_id,
            template=self._template,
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


@asynccontextmanager
async def open_sandbox(
    settings: SandboxSettings,
    template: str,
    api_key: SecretStr,
    mask_request_host: str | None = None,
    create: CreateSandbox = AsyncSandbox.create,
) -> AsyncIterator[RunSandbox]:
    """Yields a run's sandbox from template, which starts on first use and stops on
    exit"""
    sandbox = RunSandbox(settings, template, api_key, mask_request_host, create)
    try:
        yield sandbox
    finally:
        await sandbox.stop()
