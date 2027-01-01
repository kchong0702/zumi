import asyncio
import os
import tempfile
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

import psycopg
import pytest
from psycopg import sql
from pydantic import SecretStr
from uuid_utils import uuid7

from agent_runtime import AgentRuntime, RuntimeSettings, RuntimeStartError
from agent_runtime.bridge.binary import find_agent_runtime_bin
from agent_runtime.bridge.process import runtime_environment


@asynccontextmanager
async def start_test_runtime(
    database_url: str, *, overrides: Mapping[str, str] | None = None
) -> AsyncIterator[AgentRuntime]:
    """Run the runtime on a new schema of the database, dropping the schema afterwards"""
    schema_name = f"agent_runtime_{uuid7().hex}"
    settings = RuntimeSettings(
        database_url=SecretStr(database_url),
        schema_name=schema_name,
        overrides=dict(overrides or {}),
    )
    migrate = await asyncio.create_subprocess_exec(
        find_agent_runtime_bin(),
        "migrate",
        stdin=asyncio.subprocess.DEVNULL,
        env={**os.environ, **runtime_environment(settings)},
        cwd=tempfile.gettempdir(),
    )
    try:
        if await migrate.wait() != 0:
            raise RuntimeStartError(
                f"agent-runtime migrate exited with code {migrate.returncode}"
            )
        async with AgentRuntime.start(settings) as runtime:
            yield runtime
    finally:
        async with await psycopg.AsyncConnection.connect(
            database_url, autocommit=True
        ) as connection:
            await connection.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema_name)
                )
            )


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
            "worker.ack_deadline": "1s",
        },
    ) as runtime:
        yield runtime
