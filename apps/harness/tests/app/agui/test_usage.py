import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from typing import override
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import capture_logs

from src.app.agui.usage import RunUsage
from src.core.config import SpendSettings, get_settings
from src.features.runs.repository import create_usage
from src.features.runs.schemas import ModelUsage, ToolUsage
from tests.conftest import DATABASE_URL, USER, KeptUsage
from tests.features.conftest import _rows

ESTIMATED = "a model call's cost is an estimate"

needs_postgres = pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)


async def test_a_call_that_ends_as_the_run_is_cancelled_is_still_saved_once():
    saved: list[ModelUsage | ToolUsage] = []
    saving = asyncio.Event()

    class SlowUsage(KeptUsage):
        @override
        async def _save(self, usage: ModelUsage | ToolUsage) -> None:
            saving.set()
            await asyncio.sleep(0.05)
            saved.append(usage)

    usage = SlowUsage(SpendSettings())
    call = uuid4()
    await usage.on_tool_start({"name": "look_up_name"}, "", run_id=call)
    ending = asyncio.create_task(usage.on_tool_end("Ada", run_id=call))
    await saving.wait()

    ending.cancel()
    await usage.saved()

    assert [(row.agent, row.failed) for row in saved] == [("research-agent", False)]


@pytest.mark.postgres
@needs_postgres
async def test_a_save_that_failed_is_tried_once_more_when_the_run_ends(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    usage = RunUsage(
        "greeter", "openai", get_settings().spend, sessions, UUID(USER), uuid4()
    )
    call = uuid4()

    with capture_logs() as logs:
        with database.begin() as connection:
            connection.execute(text("ALTER TABLE run_tool_usage RENAME TO away"))
        await usage.on_tool_start({"name": "look_up_name"}, "", run_id=call)
        await usage.on_tool_end("Ada", run_id=call)
        with database.begin() as connection:
            connection.execute(text("ALTER TABLE away RENAME TO run_tool_usage"))
        before = _rows(database, "SELECT tool FROM run_tool_usage")
        await usage.saved()
        await usage.saved()

    assert before == []
    assert _rows(database, "SELECT tool FROM run_tool_usage") == [
        {"tool": "look_up_name"}
    ]
    assert logs == []


@pytest.mark.postgres
@needs_postgres
async def test_a_call_saved_already_is_never_saved_twice(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    call = ToolUsage(
        agent="greeter",
        tool="web_search",
        provider=None,
        failed=False,
        duration_ms=3,
        created_at=datetime(2026, 12, 25, 23, 59, tzinfo=UTC),
        cost=Decimal("0.008"),
        currency="USD",
    )

    run = uuid4()
    for usage in (call, call, call.model_copy(update={"provider": "tavily"})):
        await create_usage(sessions, UUID(USER), run, usage)

    assert _rows(
        database, "SELECT provider, created_at FROM run_tool_usage ORDER BY id"
    ) == [
        {"provider": None, "created_at": call.created_at},
        {"provider": "tavily", "created_at": call.created_at},
    ]
