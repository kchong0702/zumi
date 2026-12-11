from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence import (
    delete_task_notifications,
    list_owed_parents,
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


def _zumi(database: Engine, user: UUID | str = USER) -> UUID:
    """A general thread of Zumi's with user"""
    with database.begin() as connection:
        return connection.execute(
            text(
                "INSERT INTO threads (agent, user_id, kind)"
                " VALUES ('zumi', :user, 'general') RETURNING id"
            ),
            {"user": user},
        ).scalar_one()


async def test_each_parent_owed_news_is_listed_once_the_one_owed_longest_first(
    database: Engine, engine: AsyncEngine
):
    later, sooner, heard = (_zumi(database, uuid4()) for _ in range(3))
    _task(database, later, [(2, "interrupted", True), (4, "finished", True)])
    _task(database, sooner, [(1, "finished", True)])
    _task(database, sooner, [(3, "finished", True)])
    _task(database, heard, [(5, "finished", False)])

    owed = await list_owed_parents(engine, ["zumi"], 3)
    others = await list_owed_parents(engine, ["sothoth"], 3)

    assert [parent.id for parent in owed] == [sooner, later]
    assert others == []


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
