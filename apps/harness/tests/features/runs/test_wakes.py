from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from agent_runtime import MultitaskStrategy, RunRead, RunStatus
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from src.features.runs.repository import update_run_end
from tests.conftest import DATABASE_URL
from tests.features.conftest import _rows

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _task_run(database: Engine, parent: bool = True) -> tuple[UUID | None, UUID]:
    """A run of a research thread of a new user's, which the user's general
    thread started when parent is set, with that thread's id"""
    user = uuid4()
    with database.begin() as connection:
        zumi = connection.execute(
            text(
                "INSERT INTO threads (user_id, kind) VALUES (:user, 'general') RETURNING id"
            ),
            {"user": user},
        ).scalar_one()
        task = connection.execute(
            text(
                "INSERT INTO threads (user_id, kind, parent_thread_id)"
                " VALUES (:user, 'research', :parent) RETURNING id"
            ),
            {"user": user, "parent": zumi if parent else None},
        ).scalar_one()
        run = uuid7()
        connection.execute(
            text(
                "INSERT INTO runs (id, thread_id, client_id)"
                " VALUES (:run, :thread, 'harness')"
            ),
            {"run": run, "thread": task},
        )
    return (zumi if parent else None), run


async def _end(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, wakes: bool = True
) -> None:
    """Handles the end of the run, which succeeded, waking its thread's parent when
    wakes"""
    now = datetime.now(UTC)
    async with sessions.begin() as session:
        await update_run_end(
            session,
            RunRead(
                run_id=run_id,
                thread_id=uuid4(),
                graph_id="sothoth",
                status=RunStatus.success,
                multitask_strategy=MultitaskStrategy.enqueue,
                yields=False,
                attempt=1,
                drains=0,
                cancel_reason=None,
                error_code=None,
                error=None,
                result=None,
                taken_by=None,
                traceparent=None,
                created_at=now,
                started_at=now,
                ended_at=now,
            ),
            wakes=wakes,
            deleted=False,
        )


async def test_only_a_task_run_ended_with_wakes_leaves_a_wake_once(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    zumi, woken = _task_run(database)
    _, refused = _task_run(database)
    _, alone = _task_run(database, parent=False)

    await _end(sessions, woken)
    await _end(sessions, woken)
    await _end(sessions, refused, wakes=False)
    await _end(sessions, alone)

    assert _rows(database, "SELECT subject, message FROM outbox") == [
        {
            "subject": "threads.wake",
            "message": {"threadId": str(zumi), "runId": str(woken)},
        }
    ]
