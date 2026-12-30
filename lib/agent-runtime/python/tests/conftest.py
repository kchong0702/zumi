import os
from collections.abc import AsyncIterator

import pytest

from agent_runtime import AgentRuntime
from agent_runtime.testing import start_test_runtime


@pytest.fixture(scope="session")
def database_url() -> str:
    return os.environ["DATABASE_URL"]


@pytest.fixture(scope="session")
async def runtime(database_url: str) -> AsyncIterator[AgentRuntime]:
    async with start_test_runtime(
        database_url,
        overrides={
            "observability.log_level": "warn",
            "leases.heartbeat": "1s",
            "leases.dead_after": "3s",
            "leases.sweep_interval": "1s",
            "leases.cancel_grace": "2s",
            "streams.poll_interval": "1s",
            "ended_runs.retry_after": "1s",
        },
    ) as runtime:
        yield runtime
