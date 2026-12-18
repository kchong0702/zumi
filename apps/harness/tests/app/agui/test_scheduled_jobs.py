from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from dependency_injector import providers
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncConnection

from src.app.agui.runner import Runner
from src.app.container import Container
from src.infrastructure.persistence import ScheduledJob
from tests.conftest import DATABASE_URL

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


SOURCE = UUID("01890000-0000-7000-8000-000000000001")


class BrokenChecker:
    async def check(
        self, connection: AsyncConnection, job: ScheduledJob
    ) -> ScheduledJob | None:
        raise RuntimeError("the check broke")


@pytest.fixture
async def runner(database: Engine) -> AsyncIterator[Runner]:
    """The app's runner, serving no agents, whose source checks always fail"""
    container = Container()
    container.agents.override(providers.List())
    container.research_source_checker.override(providers.Object(BrokenChecker()))
    yield container.runner()
    await container.engine().dispose()
    await container.upkeep_engine().dispose()


def _job(database: Engine, kind: str, every: str, due: str) -> None:
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO scheduled_jobs (kind, subject, next_run_at, every, state)"
                " VALUES (:kind, :subject, now() + CAST(:due AS interval),"
                ' CAST(:every AS interval), \'{"status": "unchanged"}\')'
            ),
            {"kind": kind, "subject": str(SOURCE), "every": every, "due": due},
        )


def _jobs(database: Engine) -> list[tuple[object, ...]]:
    with database.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT kind, state, last_run_at IS NOT NULL,"
                    " round(extract(epoch FROM next_run_at - now()) / 3600)"
                    " FROM scheduled_jobs ORDER BY kind"
                )
            )
        ]


async def test_a_due_job_runs_and_is_due_again_after_its_gap(
    runner: Runner, database: Engine
):
    _job(database, "sweep_research_reads", "1 hour", "-1 minute")
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_snapshots (id, hash, kind, text)"
                " VALUES ('src_bbbbbbbbbbbb', 'b', 'page', 'A line.')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO research_sources (id, normalized_address, address)"
                " VALUES (:source, 'u', 'u')"
            ),
            {"source": SOURCE},
        )
        connection.execute(
            text(
                "INSERT INTO research_source_versions (source_id, version, snapshot_id)"
                " VALUES (:source, 1, 'src_bbbbbbbbbbbb')"
            ),
            {"source": SOURCE},
        )
        connection.execute(
            text(
                "INSERT INTO research_reads (source_id, version, found_by)"
                " VALUES (:source, 1, 'agent')"
            ),
            {"source": SOURCE},
        )

    await runner.run_jobs()

    assert _jobs(database) == [
        ("sweep_research_reads", {"status": "unchanged"}, True, 6)
    ]
    with database.connect() as connection:
        assert connection.execute(
            text(
                "SELECT (SELECT count(*) FROM research_sources),"
                " (SELECT count(*) FROM research_snapshots)"
            )
        ).one() == (0, 0)


async def test_a_failing_job_is_due_again_after_its_gap_with_its_state_kept(
    runner: Runner, database: Engine
):
    _job(database, "check_research_source", "7 days", "-1 minute")

    await runner.run_jobs()

    assert _jobs(database) == [
        ("check_research_source", {"status": "unchanged"}, True, 168)
    ]


async def test_a_job_not_yet_due_or_held_by_another_process_is_left_alone(
    runner: Runner, database: Engine
):
    _job(database, "check_research_source", "7 days", "1 hour")
    _job(database, "sweep_research_reads", "1 hour", "-1 minute")

    with database.connect() as holder:
        holder.execute(
            text(
                "SELECT * FROM scheduled_jobs WHERE kind = 'sweep_research_reads'"
                " FOR UPDATE"
            )
        )
        await runner.run_jobs()
        holder.rollback()

    assert _jobs(database) == [
        ("check_research_source", {"status": "unchanged"}, False, 1),
        ("sweep_research_reads", {"status": "unchanged"}, False, 0),
    ]


def _citing(database: Engine, cited: bool) -> UUID:
    """A user with a read of SOURCE's first version, cited or not, whose second version
    has other text"""
    user = uuid4()
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_snapshots (id, hash, kind, text)"
                " VALUES ('src_aaaaaaaaaaaa', 'a', 'page', 'A line.'),"
                " ('src_bbbbbbbbbbbb', 'b', 'page', 'Another line.')"
                " ON CONFLICT DO NOTHING"
            )
        )
        connection.execute(
            text(
                "INSERT INTO research_sources (id, normalized_address, address)"
                " VALUES (:source, 'u', 'u') ON CONFLICT DO NOTHING"
            ),
            {"source": SOURCE},
        )
        connection.execute(
            text(
                "INSERT INTO research_source_versions (source_id, version, snapshot_id)"
                " VALUES (:source, 1, 'src_aaaaaaaaaaaa'),"
                " (:source, 2, 'src_bbbbbbbbbbbb') ON CONFLICT DO NOTHING"
            ),
            {"source": SOURCE},
        )
        connection.execute(
            text(
                "WITH thread AS (INSERT INTO threads (user_id, kind)"
                " VALUES (:user, 'general') RETURNING id),"
                " run AS (INSERT INTO runs (id, thread_id, client_id, status, input)"
                " SELECT :run, id, 'app', 'finished', '{}' FROM thread)"
                " INSERT INTO research_reads (run_id, source_id, version, found_by,"
                " cited) VALUES (:run, :source, 1, 'agent', :cited)"
            ),
            {"user": user, "run": str(uuid4()), "source": SOURCE, "cited": cited},
        )
    return user


def _retry(database: Engine, user: UUID, attempts: int) -> None:
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO scheduled_jobs (kind, subject, next_run_at, every, state)"
                " VALUES ('retry_research_refresh', :subject,"
                " now() - interval '1 minute', interval '1 day',"
                " jsonb_build_object('attempts', CAST(:attempts AS int)))"
            ),
            {"subject": f"{user}:{SOURCE}", "attempts": attempts},
        )


def _refreshes(database: Engine) -> list[object]:
    with database.connect() as connection:
        return list(
            connection.execute(
                text("SELECT message FROM outbox WHERE subject = 'refreshes'")
            ).scalars()
        )


async def test_a_retry_sends_the_refresh_again_to_its_user_only(
    runner: Runner, database: Engine
):
    failed = _citing(database, cited=True)
    _citing(database, cited=True)
    _retry(database, failed, attempts=1)

    await runner.run_jobs()

    assert _refreshes(database) == [{"userId": str(failed), "sourceId": str(SOURCE)}]
    assert _jobs(database) == [("retry_research_refresh", {"attempts": 2}, True, 24)]


@pytest.mark.parametrize(
    ("attempts", "cited"), [(3, True), (0, False)], ids=["at the cap", "uncited"]
)
async def test_a_retry_at_the_cap_or_of_an_uncited_source_stops_without_sending(
    runner: Runner, database: Engine, attempts: int, cited: bool
):
    user = _citing(database, cited=cited)
    _retry(database, user, attempts=attempts)

    await runner.run_jobs()

    assert _refreshes(database) == []
    assert _jobs(database) == []
