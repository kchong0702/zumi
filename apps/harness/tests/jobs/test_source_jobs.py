import subprocess
import sys
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.sources import repository
from src.features.sources.enums import ResearchSourceCheckStatus
from src.features.sources.models import ResearchSourceCheck
from src.jobs import (
    __main__,
    check_sources,
    delete_unused_sources,
    retry_refreshes,
    sources,
)
from tests.conftest import DATABASE_URL
from tests.features.conftest import _rows

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


SOURCE = UUID("01890000-0000-7000-8000-000000000001")
OTHER = UUID("01890000-0000-7000-8000-000000000002")


class Checker:
    def __init__(self, broken: UUID | None = None, gone: UUID | None = None) -> None:
        self.broken = broken
        self.gone = gone
        self.checked: list[UUID] = []

    async def check(self, session: AsyncSession, last: ResearchSourceCheck) -> bool:
        self.checked.append(last.source_id)
        if last.source_id == self.broken:
            await session.execute(text("SELECT 1 / 0"))
        if last.source_id == self.gone:
            return False
        last.check_every *= 2
        last.status = ResearchSourceCheckStatus.unchanged
        return True


def _source(database: Engine, source: UUID) -> None:
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_sources (id, normalized_address, address)"
                " VALUES (:source, CAST(:source AS text), 'u')"
            ),
            {"source": source},
        )


def _check_due(database: Engine, source: UUID, due: str) -> None:
    """A new source checked every 7 days, next due from now"""
    _source(database, source)
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_source_checks (source_id, next_check_at,"
                " check_every, status, etag) VALUES (:source,"
                " now() + CAST(:due AS interval), interval '7 days', 'changed', 'e')"
            ),
            {"source": source, "due": due},
        )


def _checks(database: Engine) -> list[tuple[object, ...]]:
    """Each check's source, status, ETag, whether it ran and the days until the next"""
    return [
        tuple(row.values())
        for row in _rows(
            database,
            "SELECT source_id, status, etag, last_checked_at IS NOT NULL AS ran,"
            " round(extract(epoch FROM next_check_at - now()) / 86400)::int AS days"
            " FROM research_source_checks ORDER BY source_id",
        )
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


def _retry(database: Engine, user: UUID, attempts: int, due: str = "-1 minute") -> None:
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO outdated_citations (user_id, source_id, attempts,"
                " next_attempt_at) VALUES (:user, :source, :attempts,"
                " now() + CAST(:due AS interval))"
            ),
            {"user": user, "source": SOURCE, "attempts": attempts, "due": due},
        )


def _retries(database: Engine) -> list[tuple[object, ...]]:
    """Each outdated citation's user and attempts and whether it is due the next
    midnight UTC"""
    return [
        tuple(row.values())
        for row in _rows(
            database,
            "SELECT user_id, attempts, next_attempt_at"
            " = date_trunc('day', now(), 'UTC') + interval '1 day' AS midnight"
            " FROM outdated_citations",
        )
    ]


def _refreshes(database: Engine) -> list[object]:
    with database.connect() as connection:
        return list(
            connection.execute(
                text("SELECT message FROM outbox WHERE subject = 'citations.refresh'")
            ).scalars()
        )


async def test_each_due_source_is_checked_once_and_due_again_after_its_gap(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    _check_due(database, SOURCE, "-1 minute")
    _check_due(database, OTHER, "1 day")
    checker = Checker()

    assert await check_sources(sessions, checker)

    assert checker.checked == [SOURCE]
    assert _checks(database) == [
        (SOURCE, "unchanged", "e", True, 14),
        (OTHER, "changed", "e", False, 1),
    ]


async def test_a_check_that_fails_keeps_what_it_knew_and_holds_up_no_other(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    _check_due(database, SOURCE, "-2 minutes")
    _check_due(database, OTHER, "-1 minute")

    assert not await check_sources(sessions, Checker(broken=SOURCE))

    assert _checks(database) == [
        (SOURCE, "changed", "e", True, 7),
        (OTHER, "unchanged", "e", True, 14),
    ]


async def test_a_source_with_no_text_is_checked_no_more(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    _check_due(database, SOURCE, "-1 minute")

    assert await check_sources(sessions, Checker(gone=SOURCE))

    assert _checks(database) == []


async def test_a_check_another_process_holds_is_left_to_it(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    _check_due(database, SOURCE, "-2 minutes")
    _check_due(database, OTHER, "-1 minute")
    checker = Checker()

    with database.connect() as holder:
        holder.execute(
            text(
                "SELECT * FROM research_source_checks WHERE source_id = :source"
                " FOR UPDATE"
            ),
            {"source": SOURCE},
        )
        assert await check_sources(sessions, checker)
        holder.rollback()

    assert checker.checked == [OTHER]


async def test_a_retry_sends_the_refresh_again_to_its_user_only(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    failed = _citing(database, cited=True)
    _citing(database, cited=True)
    _retry(database, failed, attempts=1)

    assert await retry_refreshes(sessions, 3)

    assert _refreshes(database) == [{"userId": str(failed), "sourceId": str(SOURCE)}]
    assert _retries(database) == [(failed, 2, True)]


async def test_a_retry_not_due_or_held_by_another_process_is_left_alone(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    later, held = _citing(database, cited=True), _citing(database, cited=True)
    _retry(database, later, attempts=0, due="1 day")
    _retry(database, held, attempts=0)

    with database.connect() as holder:
        holder.execute(
            text("SELECT * FROM outdated_citations WHERE user_id = :user FOR UPDATE"),
            {"user": held},
        )
        assert await retry_refreshes(sessions, 3)
        holder.rollback()

    assert _refreshes(database) == []


@pytest.mark.parametrize(
    ("attempts", "cited"), [(3, True), (0, False)], ids=["at the cap", "uncited"]
)
async def test_a_retry_at_the_cap_or_of_an_uncited_source_stops_without_sending(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    attempts: int,
    cited: bool,
):
    user = _citing(database, cited=cited)
    _retry(database, user, attempts=attempts)

    assert await retry_refreshes(sessions, 3)

    assert _refreshes(database) == []
    assert _retries(database) == []


async def test_a_retry_that_fails_uses_no_attempt_and_holds_up_no_other(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    monkeypatch: pytest.MonkeyPatch,
):
    failing, working = _citing(database, cited=True), _citing(database, cited=True)
    _retry(database, failing, attempts=1, due="-2 minutes")
    _retry(database, working, attempts=1)

    async def create_refresh(
        session: AsyncSession, user_id: UUID, source_id: UUID
    ) -> bool:
        if user_id == failing:
            await session.execute(text("SELECT 1 / 0"))
        return await repository.create_refresh(session, user_id, source_id)

    monkeypatch.setattr(sources, "create_refresh", create_refresh)

    assert not await retry_refreshes(sessions, 3)

    assert _refreshes(database) == [{"userId": str(working), "sourceId": str(SOURCE)}]
    assert sorted(_retries(database), key=str) == sorted(
        [(failing, 1, True), (working, 2, True)], key=str
    )


async def test_a_source_that_cant_be_deleted_holds_up_no_other(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    monkeypatch: pytest.MonkeyPatch,
):
    _source(database, SOURCE)
    _source(database, OTHER)

    async def delete_unread_source(session: AsyncSession, source_id: UUID) -> None:
        if source_id == SOURCE:
            raise OperationalError("DELETE", {}, Exception("the connection broke"))
        await repository.delete_unread_source(session, source_id)

    monkeypatch.setattr(sources, "delete_unread_source", delete_unread_source)

    assert not await delete_unused_sources(sessions, timedelta(days=7))

    assert _rows(database, "SELECT id FROM research_sources") == [{"id": SOURCE}]


def test_each_command_does_its_due_work_and_exits(database: Engine):
    _check_due(database, SOURCE, "-1 minute")
    user = _citing(database, True)
    _retry(database, user, 1)
    _source(database, OTHER)

    for command in ("retry-refreshes", "delete-uncited-reads", "check-sources"):
        ran = subprocess.run(
            [sys.executable, "-m", "src.jobs", command],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert ran.returncode == 0, ran.stderr

    assert _refreshes(database) == [{"userId": str(user), "sourceId": str(SOURCE)}]
    assert _rows(database, "SELECT id FROM research_sources") == [{"id": SOURCE}]
    assert [ran for _, _, _, ran, _ in _checks(database)] == [True]


@pytest.mark.parametrize(("worked", "code"), [(True, 0), (False, 1)])
def test_a_command_exits_1_when_some_of_its_work_failed(
    database: Engine, monkeypatch: pytest.MonkeyPatch, worked: bool, code: int
):
    async def retry_refreshes(*_: object) -> bool:
        return worked

    monkeypatch.setattr(__main__, "retry_refreshes", retry_refreshes)
    monkeypatch.setattr(__main__, "configure_logging", lambda: None)
    monkeypatch.setattr(sys, "argv", ["src.jobs", "retry-refreshes"])

    with pytest.raises(SystemExit) as stopped:
        __main__.main()

    assert stopped.value.code == code


def test_a_command_that_cant_reach_the_database_exits_non_zero(
    database: Engine, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv(
        "ZUMI_HARNESS_DATABASE__URL", "postgresql+psycopg://zumi:zumi@127.0.0.1:1/zumi"
    )

    ran = subprocess.run(
        [sys.executable, "-m", "src.jobs", "retry-refreshes"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert ran.returncode != 0
