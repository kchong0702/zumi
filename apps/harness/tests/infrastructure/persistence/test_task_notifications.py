from uuid import UUID

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence import (
    delete_task_notifications,
    list_task_notifications,
)
from tests.app.agui.test_router import _rows
from tests.conftest import DATABASE_URL, USER

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _task(database: Engine, parent: UUID, runs: list[tuple[int, str, bool]]) -> UUID:
    """A deep research thread of parent's whose runs, each started at the minute,
    with the status and whether its news is owed, are given in runs"""
    with database.begin() as connection:
        thread = connection.execute(
            text(
                "INSERT INTO threads (agent, user_id, kind, parent_thread_id)"
                " VALUES ('sothoth', :user, 'deep_research', :parent) RETURNING id"
            ),
            {"user": USER, "parent": parent},
        ).scalar_one()
        for minute, status, owed in runs:
            run = f"{thread}-{minute}"
            connection.execute(
                text(
                    "INSERT INTO runs (id, thread_id, client_id, status, input,"
                    " created_at) VALUES (:run, :thread, 'harness', :status, '{}',"
                    " timestamp '2026-12-01' + make_interval(mins => :minute))"
                ),
                {"run": run, "thread": thread, "status": status, "minute": minute},
            )
            if owed:
                connection.execute(
                    text("INSERT INTO task_notifications (run_id) VALUES (:run)"),
                    {"run": run},
                )
    return thread


def _zumi(database: Engine) -> UUID:
    """A general thread of Zumi's"""
    with database.begin() as connection:
        return connection.execute(
            text(
                "INSERT INTO threads (agent, user_id, kind)"
                " VALUES ('zumi', :user, 'general') RETURNING id"
            ),
            {"user": USER},
        ).scalar_one()


async def test_only_each_task_threads_latest_run_is_owed_oldest_first(
    database: Engine, engine: AsyncEngine
):
    zumi = _zumi(database)
    waited = _task(database, zumi, [(1, "interrupted", True), (4, "finished", True)])
    ended = _task(database, zumi, [(2, "finished", True)])
    _task(database, zumi, [(3, "finished", True), (5, "running", False)])

    owed = await list_task_notifications(engine, ["zumi"])

    assert [(news.task_id, news.run.id, news.run.status) for news in owed] == [
        (ended, f"{ended}-2", "finished"),
        (waited, f"{waited}-4", "finished"),
    ]


async def test_forgetting_a_runs_news_forgets_its_threads_earlier_news_only(
    database: Engine, engine: AsyncEngine
):
    zumi = _zumi(database)
    task = _task(
        database,
        zumi,
        [(1, "interrupted", True), (2, "finished", True), (3, "finished", True)],
    )
    other = _task(database, zumi, [(1, "finished", True)])

    await delete_task_notifications(engine, [f"{task}-2"])

    assert _rows(database, "SELECT run_id FROM task_notifications ORDER BY run_id") == [
        {"run_id": run} for run in sorted([f"{task}-3", f"{other}-1"])
    ]
