import asyncio
from typing import Any

import pytest
from pydantic import SecretStr

from agent_runtime import (
    AgentRuntime,
    RuntimeExited,
    RuntimeObservabilitySettings,
    RuntimeSettings,
    RuntimeStartError,
)
from agent_runtime.bridge.process import runtime_environment
from agent_runtime.testing import start_test_runtime


def test_settings_become_runtime_variables() -> None:
    settings = RuntimeSettings(
        database_url=SecretStr("postgresql://localhost/zumi"),
        schema_name="runtime",
        observability=RuntimeObservabilitySettings(
            log_format="text", tracing_enabled=True
        ),
        max_message_size=1024,
        overrides={"leases.heartbeat": "5s"},
    )

    assert runtime_environment(settings) == {
        "AGENT_RUNTIME_DATABASE__URL": "postgresql://localhost/zumi",
        "AGENT_RUNTIME_DATABASE__SCHEMA_NAME": "runtime",
        "AGENT_RUNTIME_SERVER__MAX_MESSAGE_SIZE": "1024",
        "AGENT_RUNTIME_OBSERVABILITY__LOG_FORMAT": "text",
        "AGENT_RUNTIME_OBSERVABILITY__TRACING_ENABLED": "true",
        "AGENT_RUNTIME_LEASES__HEARTBEAT": "5s",
    }


async def test_a_runtime_that_fails_to_start_says_why(database_url: str) -> None:
    settings = RuntimeSettings(
        database_url=SecretStr(database_url), overrides={"leases.dead_after": "1s"}
    )

    with pytest.raises(
        RuntimeStartError, match="dead_after must be at least twice heartbeat"
    ):
        async with AgentRuntime.start(settings):
            pass


async def test_the_block_ends_when_the_runtime_dies(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    processes: list[asyncio.subprocess.Process] = []
    create_subprocess_exec = asyncio.create_subprocess_exec

    async def remember(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        process = await create_subprocess_exec(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", remember)

    with pytest.raises(RuntimeExited):
        async with start_test_runtime(database_url):
            processes[-1].kill()
            await asyncio.sleep(10)
