from datetime import UTC, datetime
from functools import partial
from uuid import UUID, uuid4

import pytest
from ag_ui.core import RunErrorEvent, RunFinishedEvent
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.runs.enums import RunErrorCode, RunStatus
from src.features.runs.repository import update_run_end
from src.features.runs.schemas import RunResult
from src.infrastructure.sources import record_cited_sources
from tests.app.agui.test_router import _rows
from tests.conftest import DATABASE_URL, event_stream_on

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _task_run(database: Engine, parent: bool = True) -> tuple[UUID | None, str]:
    """A pending run of a research thread of a new user's, which the user's general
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
        run = str(uuid4())
        connection.execute(
            text(
                "INSERT INTO runs (id, thread_id, client_id, status, input)"
                " VALUES (:run, :thread, 'harness', 'pending', '{}')"
            ),
            {"run": run, "thread": task},
        )
    return (zumi if parent else None), run


async def _end(
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    error_code: RunErrorCode | None = None,
) -> None:
    """Ends the pending run, as an error with error_code when given"""
    event = (
        RunFinishedEvent(thread_id="t", run_id=run_id)
        if error_code is None
        else RunErrorEvent(message="failed", code=error_code)
    )
    async with sessions() as session:
        await update_run_end(
            session,
            event_stream_on(sessions),
            run_id,
            None,
            "sothoth",
            RunResult(
                status=RunStatus.finished if error_code is None else RunStatus.error,
                error_code=error_code,
                error=None,
                event=event,
                first_token_at=None,
                finished_at=datetime.now(UTC),
                answer="",
                model_usage=[],
                tool_usage=[],
            ),
            partial(record_cited_sources, 7),
        )


async def test_only_a_task_run_whose_resume_wasnt_refused_leaves_a_wake(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    zumi, woken = _task_run(database)
    _, refused = _task_run(database)
    _, alone = _task_run(database, parent=False)

    await _end(sessions, woken)
    await _end(sessions, refused, RunErrorCode.invalid_resume)
    await _end(sessions, alone)

    assert _rows(database, "SELECT subject, message FROM outbox") == [
        {"subject": "wakes", "message": {"threadId": str(zumi), "runId": woken}}
    ]
