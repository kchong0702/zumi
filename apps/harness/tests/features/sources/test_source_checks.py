from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import Engine, Row, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7
from youtube_transcript_api import FetchedTranscript

from src.core.config import SourceRefreshSettings, SourcesSettings
from src.features.sources.domain import moved_citations, outdated_claims
from src.features.sources.enums import ResearchSourceCheckStatus
from src.features.sources.models import ResearchSourceCheck
from src.features.sources.repository import (
    count_refresh_tokens,
    create_refresh,
    create_research_source_checks,
    delete_run_outdated_citation,
    delete_source_check,
    update_cited_reads,
    update_source_check,
)
from src.features.sources.service import SourceService, record_cited_sources
from src.infrastructure.sources import SourceReader, pinned
from tests.conftest import DATABASE_URL, USER
from tests.infrastructure.sources.test_reuse import _run_of

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

PAGE = "https://example.org/pods"

OLD = (
    b"<html><body><article><p>A pod runs containers. It shares a network.</p>"
    b"</article></body></html>"
)

NEW = (
    b"<html><body><article><p>A pod runs containers. It has one IP address.</p>"
    b"</article></body></html>"
)


class Site:
    def __init__(self, page: bytes, etag: str | None = None) -> None:
        self.page = page
        self.etag = etag
        self.asked: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        headers = {"Content-Type": "text/html"}
        if self.etag is not None:
            headers["ETag"] = self.etag
            if request.headers.get("If-None-Match") == self.etag:
                return httpx.Response(304, headers=headers)
        return httpx.Response(200, headers=headers, content=self.page)


def _no_captions(video: str, languages: Sequence[str]) -> FetchedTranscript:
    raise AssertionError("no video is read")


async def _read(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, site: Site
) -> UUID:
    """Reads PAGE in the run and marks the read cited, returning its source's id"""
    read = await SourceReader(
        sessions,
        run_id,
        SourcesSettings(),
        httpx.MockTransport(site),
        _no_captions,
        None,
        None,
        None,
        None,
        None,
    ).read(PAGE, from_user=False)
    async with sessions.begin() as session:
        await session.execute(text("UPDATE research_reads SET cited = true"))
    return read.source_id


async def _cite(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, site: Site
) -> UUID:
    """Reads PAGE in the run and adds its source's check as the run's end does"""
    source_id = await _read(sessions, run_id, site)
    async with sessions.begin() as session:
        await create_research_source_checks(session, run_id, timedelta(days=7), pinned)
    return source_id


def _checker(
    sessions: async_sessionmaker[AsyncSession], transport: httpx.AsyncBaseTransport
) -> SourceService:
    return SourceService(
        sessions,
        SourcesSettings(),
        SourceRefreshSettings(first_check_days=7, max_check_days=20),
        transport,
        _no_captions,
    )


async def _check(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    checker: SourceService,
    source_id: UUID,
) -> Row | None:
    """Checks the source as the check-sources job does, and returns its check as
    recorded, none once deleted"""
    async with sessions.begin() as session:
        check = await session.get_one(ResearchSourceCheck, source_id)
        if await checker.check(session, check):
            await update_source_check(session, check)
        else:
            await delete_source_check(session, source_id)
    with database.connect() as connection:
        return connection.execute(
            text(
                "SELECT source_id, check_every, status, snapshot_id, etag,"
                " last_modified FROM research_source_checks WHERE source_id = :id"
            ),
            {"id": source_id},
        ).one_or_none()


def _refreshes(database: Engine) -> list[object]:
    with database.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT message FROM outbox WHERE subject = 'citations.refresh' ORDER BY id"
                )
            ).scalars()
        )


def _versions(database: Engine) -> list[tuple[object, ...]]:
    """Each version's number and snapshot, oldest first"""
    with database.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT version, snapshot_id FROM research_source_versions"
                    " ORDER BY version"
                )
            )
        ]


def _retries(database: Engine) -> list[tuple[object, ...]]:
    """Each outdated citation's user, source and attempts and whether it is due the
    next midnight UTC"""
    with database.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT user_id::text, source_id, attempts, next_attempt_at"
                    " = date_trunc('day', now(), 'UTC') + interval '1 day'"
                    " FROM outdated_citations ORDER BY user_id"
                )
            )
        ]


async def test_a_cited_source_is_first_checked_a_week_after_its_run_ends(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    source_id = await _cite(sessions, run_id, Site(OLD))

    with database.connect() as connection:
        found = connection.execute(
            text(
                "SELECT source_id, check_every, status, last_checked_at,"
                " next_check_at - now() > interval '6 days' AS later"
                " FROM research_source_checks"
            )
        ).one()

    assert tuple(found) == (
        source_id,
        timedelta(days=7),
        None,
        None,
        True,
    )


@pytest.mark.parametrize(
    "url", ["https://arxiv.org/abs/2401.01234v2", f"asset:{'a1' * 32}"]
)
async def test_a_source_whose_address_pins_a_version_gets_no_check(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine, url: str
):
    await _read(sessions, run_id, Site(OLD))
    with database.begin() as connection:
        connection.execute(
            text("UPDATE research_sources SET address = :url"), {"url": url}
        )

    async with sessions.begin() as session:
        await create_research_source_checks(session, run_id, timedelta(days=7), pinned)

    with database.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM research_source_checks")
            ).scalar()
            == 0
        )


async def test_an_unchanged_source_waits_twice_as_long_for_each_next_check(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(sessions, run_id, site)
    checker = _checker(sessions, httpx.MockTransport(site))

    checked = [await _check(sessions, database, checker, source_id) for _ in "abc"]

    assert [check and check.check_every for check in checked] == [
        timedelta(days=14),
        timedelta(days=20),
        timedelta(days=20),
    ]
    assert [check and check.status for check in checked] == [
        ResearchSourceCheckStatus.unchanged
    ] * 3
    assert len(_versions(database)) == 1
    assert _refreshes(database) == []


async def test_a_new_file_with_the_same_text_is_unchanged(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(sessions, run_id, site)
    site.page = OLD.replace(b"<body>", b"<body><!-- ad 42 -->")

    checked = await _check(
        sessions, database, _checker(sessions, httpx.MockTransport(site)), source_id
    )

    assert checked is not None
    assert checked.status == ResearchSourceCheckStatus.unchanged
    assert len(_versions(database)) == 1


async def test_a_changed_source_adds_a_version_and_refreshes_each_user_citing_an_older_one(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(sessions, run_id, site)
    reader = uuid4()
    other_run = uuid7()
    with database.begin() as connection:
        connection.execute(
            text(
                "WITH thread AS (INSERT INTO threads (user_id, kind)"
                " VALUES (:user, 'general') RETURNING id),"
                " run AS (INSERT INTO runs (id, thread_id, client_id)"
                " SELECT :run, id, 'app' FROM thread)"
                " INSERT INTO research_reads (run_id, source_id, version, found_by,"
                " cited) VALUES (:run, :source, 1, 'agent', true)"
            ),
            {"user": reader, "source": source_id, "run": other_run},
        )
    checker = _checker(sessions, httpx.MockTransport(site))
    site.page = NEW

    changed = await _check(sessions, database, checker, source_id)
    sent = _refreshes(database)
    still = await _check(sessions, database, checker, source_id)

    assert changed is not None and still is not None
    assert changed.status == ResearchSourceCheckStatus.changed
    assert changed.check_every == timedelta(days=7)
    assert [version for version, _ in _versions(database)] == [1, 2]
    users = sorted((USER, str(reader)))
    assert sorted(sent, key=str) == sorted(
        ({"userId": user, "sourceId": str(source_id)} for user in users), key=str
    )
    assert still.status == ResearchSourceCheckStatus.unchanged
    assert len(_refreshes(database)) == 2
    assert _retries(database) == [(user, source_id, 0, True) for user in users]


async def test_a_run_that_reads_a_change_refreshes_each_user_citing_older_text_once(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    source_id = await _cite(sessions, run_id, Site(OLD))
    await _read(sessions, _run_of(database, str(uuid4())), Site(NEW))
    sent = _refreshes(database)

    checked = await _check(
        sessions,
        database,
        _checker(sessions, httpx.MockTransport(Site(NEW))),
        source_id,
    )

    assert [version for version, _ in _versions(database)] == [1, 2]
    assert sent == [{"userId": USER, "sourceId": str(source_id)}]
    assert _retries(database) == [(USER, source_id, 0, True)]
    assert checked is not None
    assert checked.status == ResearchSourceCheckStatus.unchanged
    assert _refreshes(database) == sent


async def test_a_source_that_changes_again_while_its_refresh_waits_sends_no_second_one(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(sessions, run_id, site)
    checker = _checker(sessions, httpx.MockTransport(site))
    site.page = NEW
    await _check(sessions, database, checker, source_id)
    site.page = NEW.replace(b"one IP address", b"two IP addresses")

    await _check(sessions, database, checker, source_id)

    assert _refreshes(database) == [{"userId": USER, "sourceId": str(source_id)}]
    assert _retries(database) == [(USER, source_id, 0, True)]


async def test_a_refresh_keeps_an_outdated_citation_recorded_again_after_it_was_sent(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    source_id = await _cite(sessions, run_id, Site(OLD))
    await _read(sessions, _run_of(database, str(uuid4())), Site(NEW))

    await delete_run_outdated_citation(sessions, run_id, source_id)

    assert _retries(database) == [(USER, source_id, 0, True)]


async def test_a_read_cited_after_its_source_changed_refreshes_its_user(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    read = await SourceReader(
        sessions,
        run_id,
        SourcesSettings(),
        httpx.MockTransport(Site(OLD)),
        _no_captions,
        None,
        None,
        None,
        None,
        None,
    ).read(PAGE, from_user=False)
    await _read(sessions, _run_of(database, str(uuid4())), Site(NEW))
    async with sessions.begin() as session:
        await session.execute(
            text("UPDATE research_reads SET cited = false WHERE run_id = :run"),
            {"run": run_id},
        )

    await update_cited_reads(sessions, run_id, [read.snapshot_id])

    assert {"userId": USER, "sourceId": str(read.source_id)} in _refreshes(database)
    assert (USER, read.source_id, 0, True) in _retries(database)


async def test_a_check_after_a_run_read_a_change_asks_without_the_etag_it_kept(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    site = Site(OLD, etag='"v1"')
    source_id = await _cite(sessions, run_id, site)
    checker = _checker(sessions, httpx.MockTransport(site))
    await _check(sessions, database, checker, source_id)
    await _read(sessions, _run_of(database, USER), Site(NEW))

    back = await _check(sessions, database, checker, source_id)

    assert "If-None-Match" not in site.asked[-1].headers
    assert back is not None
    assert back.status == ResearchSourceCheckStatus.changed
    [(_, first), _, (_, third)] = _versions(database)
    assert third == first


async def test_a_user_who_cites_only_a_search_result_of_a_changed_source_gets_no_refresh(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(sessions, run_id, site)
    searcher = uuid4()
    with database.begin() as connection:
        connection.execute(
            text(
                "WITH snapshot AS (INSERT INTO research_snapshots (id, hash, kind,"
                " text) VALUES ('src_snippet', 'snippet', 'snippet',"
                " 'Pods run containers.') RETURNING id),"
                " version AS (INSERT INTO research_source_versions (source_id,"
                " version, snapshot_id) SELECT :source, 2, id FROM snapshot"
                " RETURNING version),"
                " thread AS (INSERT INTO threads (user_id, kind)"
                " VALUES (:user, 'general') RETURNING id),"
                " run AS (INSERT INTO runs (id, thread_id, client_id)"
                " SELECT :run, id, 'app' FROM thread)"
                " INSERT INTO research_reads (run_id, source_id, version, found_by,"
                " cited) SELECT :run, :source, version, 'agent', true"
                " FROM version"
            ),
            {"user": searcher, "source": source_id, "run": uuid7()},
        )
    site.page = NEW

    await _check(
        sessions, database, _checker(sessions, httpx.MockTransport(site)), source_id
    )

    assert _refreshes(database) == [{"userId": USER, "sourceId": str(source_id)}]
    async with sessions.begin() as session:
        assert not await create_refresh(session, searcher, source_id)


async def test_a_user_whose_quiz_alone_cites_a_changed_source_gets_no_refresh(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(sessions, run_id, site)
    quizzer = uuid4()
    quiz_run = uuid7()
    with database.begin() as connection:
        connection.execute(
            text(
                "WITH thread AS (INSERT INTO threads (user_id, kind)"
                " VALUES (:user, 'research') RETURNING id),"
                " run AS (INSERT INTO runs (id, thread_id, client_id)"
                " SELECT :run, id, 'app' FROM thread)"
                " INSERT INTO research_reads (run_id, source_id, version, found_by)"
                " VALUES (:run, :source, 1, 'agent')"
            ),
            {"user": quizzer, "source": source_id, "run": quiz_run},
        )
        connection.execute(
            text(
                "WITH quiz AS (INSERT INTO quizzes (id, user_id, run_id, topic, type)"
                " VALUES (gen_random_uuid(), :user, :run, 'Pods', 'quick')"
                " RETURNING id),"
                " question AS (INSERT INTO quiz_questions (quiz_id, question_number,"
                " format, question) SELECT id, 1, 'multiple_choice', 'What runs?'"
                " FROM quiz RETURNING quiz_id)"
                " INSERT INTO quiz_citations (quiz_id, question_number, source_id,"
                " version, line_start, line_end)"
                " SELECT quiz_id, 1, :source, 1, 1, 1 FROM question"
            ),
            {"user": quizzer, "source": source_id, "run": quiz_run},
        )
    async with sessions.begin() as session:
        await record_cited_sources(7, session, quiz_run)
    site.page = NEW

    await _check(
        sessions, database, _checker(sessions, httpx.MockTransport(site)), source_id
    )

    assert _refreshes(database) == [{"userId": USER, "sourceId": str(source_id)}]
    assert _retries(database) == [(USER, source_id, 0, True)]
    async with sessions.begin() as session:
        assert not await create_refresh(session, quizzer, source_id)


async def test_text_that_changes_back_is_a_new_version_of_the_old_snapshot_and_refreshes_no_one_citing_that_text(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(sessions, run_id, site)
    checker = _checker(sessions, httpx.MockTransport(site))
    site.page = NEW
    await _check(sessions, database, checker, source_id)
    site.page = OLD

    back = await _check(sessions, database, checker, source_id)

    assert back is not None
    assert back.status == ResearchSourceCheckStatus.changed
    [(_, first), (_, second), (_, third)] = _versions(database)
    assert third == first != second
    assert len(_refreshes(database)) == 1


async def test_a_source_that_answers_not_modified_is_not_read_again(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    site = Site(OLD, etag='"v1"')
    source_id = await _cite(sessions, run_id, site)
    checker = _checker(sessions, httpx.MockTransport(site))

    first = await _check(sessions, database, checker, source_id)
    second = await _check(sessions, database, checker, source_id)

    assert first is not None and second is not None
    assert first.etag == '"v1"'
    assert site.asked[-1].headers["If-None-Match"] == '"v1"'
    assert second.status == ResearchSourceCheckStatus.unchanged
    assert second.etag == '"v1"'
    assert second.check_every == timedelta(days=20)


async def test_a_source_that_cant_be_read_is_checked_again_after_the_same_wait(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    source_id = await _cite(sessions, run_id, Site(OLD))

    checked = await _check(
        sessions,
        database,
        _checker(sessions, httpx.MockTransport(lambda request: httpx.Response(404))),
        source_id,
    )

    assert checked is not None
    assert checked.status == ResearchSourceCheckStatus.unreadable
    assert checked.check_every == timedelta(days=7)


async def test_a_gone_source_is_no_longer_checked(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, database: Engine
):
    await _cite(sessions, run_id, Site(OLD))
    with database.begin() as connection:
        connection.execute(text("DELETE FROM research_reads"))
        connection.execute(text("DELETE FROM research_sources"))

    with database.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM research_source_checks")
            ).scalar()
            == 0
        )


def test_a_citation_moves_only_when_its_lines_are_still_there_word_for_word():
    old = ["Pods", "A pod runs containers.", "It shares a network.", "Bye."]
    new = ["Pods", "Intro.", "A pod runs containers.", "It shares a network.", "Bye!"]
    page = (
        "Pods hold containers [src_aaaaaaaaaaaa:2]. They share one network "
        "[src_aaaaaaaaaaaa:2-3]. They say bye [src_aaaaaaaaaaaa:4]. "
        "Elsewhere [src_bbbbbbbbbbbb:2] and past the end [src_aaaaaaaaaaaa:4-5]."
    )

    moved = moved_citations(page, "src_aaaaaaaaaaaa", old, "src_cccccccccccc", new)

    assert moved == (
        "Pods hold containers [src_cccccccccccc:3]. They share one network "
        "[src_cccccccccccc:3-4]. They say bye [src_aaaaaaaaaaaa:4]. "
        "Elsewhere [src_bbbbbbbbbbbb:2] and past the end [src_aaaaaaaaaaaa:4-5]."
    )


def test_a_claim_left_on_the_old_snapshot_is_highlighted_once_after_its_list_mark():
    page = (
        "- Pods run containers [src_aaaaaaaaaaaa:1]. "
        "They share a network [src_bbbbbbbbbbbb:2].\n"
    )

    marked = outdated_claims(
        outdated_claims(page, ["src_aaaaaaaaaaaa"]), ["src_aaaaaaaaaaaa"]
    )

    assert marked == (
        "- ==[outdated] Pods run containers [src_aaaaaaaaaaaa:1].== "
        "They share a network [src_bbbbbbbbbbbb:2].\n"
    )


async def test_only_refresh_tokens_paid_in_the_currency_count_toward_the_budget(
    database: Engine, sessions: async_sessionmaker[AsyncSession], run_id: UUID
):
    with database.begin() as connection:
        connection.execute(
            text("UPDATE threads SET kind = 'background', subject = 'source_refresh'")
        )
        connection.execute(
            text(
                "INSERT INTO run_model_usage (user_id, run_id, agent, provider, model,"
                " input_tokens, output_tokens, reasoning_tokens, cached_input_tokens,"
                " cache_write_input_tokens, cost, currency)"
                " SELECT :user, :run, 'sothoth', 'openai', 'gpt-6-luna', 90, 20, 0, 0,"
                " 0, 1, currency FROM unnest(ARRAY['USD', 'EUR']) AS currency"
            ),
            {"user": USER, "run": run_id},
        )

    since = datetime.now(UTC) - timedelta(hours=1)

    assert await count_refresh_tokens(sessions, run_id, since, "USD") == 110
