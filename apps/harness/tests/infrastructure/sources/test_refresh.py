from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from ag_ui.core import RunFinishedEvent
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine
from youtube_transcript_api import FetchedTranscript

from src.core.config import SourceRefreshSettings, SourcesSettings
from src.infrastructure.persistence import (
    JobKind,
    ResearchSourceCheckStatus,
    RunEnd,
    RunStatus,
    ScheduledJob,
    create_refresh,
    create_research_source_checks,
    delete_scheduled_job,
    update_run_end,
    update_scheduled_job,
)
from src.infrastructure.sources import (
    ResearchSourceChecker,
    SourceReader,
    moved_citations,
    outdated_claims,
    pinned,
)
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


async def _read(engine: AsyncEngine, run_id: str, site: Site) -> UUID:
    """Reads PAGE in the run and marks the read cited, returning its source's id"""
    read = await SourceReader(
        engine,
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
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE research_reads SET cited = true"))
    return read.source_id


async def _cite(engine: AsyncEngine, run_id: str, site: Site) -> UUID:
    """Reads PAGE in the run and adds its source's check as the run's end does"""
    source_id = await _read(engine, run_id, site)
    async with engine.begin() as connection:
        await create_research_source_checks(
            connection, run_id, timedelta(days=7), pinned
        )
    return source_id


def _checker(
    engine: AsyncEngine, transport: httpx.AsyncBaseTransport
) -> ResearchSourceChecker:
    return ResearchSourceChecker(
        engine,
        SourcesSettings(),
        SourceRefreshSettings(first_check_days=7, max_check_days=20),
        transport,
        _no_captions,
    )


async def _check(
    engine: AsyncEngine,
    database: Engine,
    checker: ResearchSourceChecker,
    source_id: UUID,
) -> ScheduledJob | None:
    """Runs the source's check_research_source job as the runner does, recording what
    it found"""
    with database.connect() as connection:
        row = connection.execute(
            text(
                "SELECT kind, subject, every, state FROM scheduled_jobs"
                " WHERE kind = 'check_research_source' AND subject = :id"
            ),
            {"id": str(source_id)},
        ).one()
    job = ScheduledJob.model_validate(row._asdict())
    async with engine.begin() as connection:
        ran = await checker.check(connection, job)
        if ran is None:
            await delete_scheduled_job(connection, job)
        else:
            await update_scheduled_job(connection, ran)
    return ran


def _refreshes(database: Engine) -> list[object]:
    with database.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT message FROM outbox WHERE subject = 'refreshes' ORDER BY id"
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
    """Each retry_research_refresh job's subject, state and whether it is due the next
    midnight UTC"""
    with database.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT subject, state,"
                    " next_run_at = date_trunc('day', now(), 'UTC') + interval '1 day'"
                    " FROM scheduled_jobs WHERE kind = 'retry_research_refresh'"
                    " ORDER BY subject"
                )
            )
        ]


async def test_a_cited_source_is_first_checked_a_week_after_its_run_ends(
    engine: AsyncEngine, run_id: str, database: Engine
):
    source_id = await _cite(engine, run_id, Site(OLD))

    with database.connect() as connection:
        found = connection.execute(
            text(
                "SELECT kind, subject, every, state,"
                " next_run_at - now() > interval '6 days' AS later FROM scheduled_jobs"
            )
        ).one()

    assert tuple(found) == (
        JobKind.check_research_source,
        str(source_id),
        timedelta(days=7),
        {},
        True,
    )


@pytest.mark.parametrize(
    "url", ["https://arxiv.org/abs/2401.01234v2", f"asset:{'a1' * 32}"]
)
async def test_a_source_whose_address_pins_a_version_gets_no_check(
    engine: AsyncEngine, run_id: str, database: Engine, url: str
):
    await _read(engine, run_id, Site(OLD))
    with database.begin() as connection:
        connection.execute(
            text("UPDATE research_sources SET address = :url"), {"url": url}
        )

    async with engine.begin() as connection:
        await create_research_source_checks(
            connection, run_id, timedelta(days=7), pinned
        )

    with database.connect() as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM scheduled_jobs")).scalar()
            == 0
        )


async def test_an_unchanged_source_waits_twice_as_long_for_each_next_check(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    checker = _checker(engine, httpx.MockTransport(site))

    checked = [await _check(engine, database, checker, source_id) for _ in "abc"]

    assert [job and job.every for job in checked] == [
        timedelta(days=14),
        timedelta(days=20),
        timedelta(days=20),
    ]
    assert [job and job.state["status"] for job in checked] == [
        ResearchSourceCheckStatus.unchanged
    ] * 3
    assert len(_versions(database)) == 1
    assert _refreshes(database) == []


async def test_a_new_file_with_the_same_text_is_unchanged(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    site.page = OLD.replace(b"<body>", b"<body><!-- ad 42 -->")

    checked = await _check(
        engine, database, _checker(engine, httpx.MockTransport(site)), source_id
    )

    assert checked is not None
    assert checked.state["status"] == ResearchSourceCheckStatus.unchanged
    assert len(_versions(database)) == 1


async def test_a_changed_source_adds_a_version_and_refreshes_each_user_citing_an_older_one(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    reader = uuid4()
    with database.begin() as connection:
        connection.execute(
            text(
                "WITH thread AS (INSERT INTO threads (user_id, kind)"
                " VALUES (:user, 'general') RETURNING id),"
                " run AS (INSERT INTO runs (id, thread_id, client_id, status, input)"
                " SELECT 'other-run', id, 'app', 'finished', '{}' FROM thread)"
                " INSERT INTO research_reads (run_id, source_id, version, found_by,"
                " cited) VALUES ('other-run', :source, 1, 'agent', true)"
            ),
            {"user": reader, "source": source_id},
        )
    checker = _checker(engine, httpx.MockTransport(site))
    site.page = NEW

    changed = await _check(engine, database, checker, source_id)
    sent = _refreshes(database)
    still = await _check(engine, database, checker, source_id)

    assert changed is not None and still is not None
    assert changed.state["status"] == ResearchSourceCheckStatus.changed
    assert changed.every == timedelta(days=7)
    assert [version for version, _ in _versions(database)] == [1, 2]
    users = sorted((USER, str(reader)))
    assert sorted(sent, key=str) == sorted(
        ({"userId": user, "sourceId": str(source_id)} for user in users), key=str
    )
    assert still.state["status"] == ResearchSourceCheckStatus.unchanged
    assert len(_refreshes(database)) == 2
    assert _retries(database) == [
        (f"{user}:{source_id}", {"attempts": 0}, True) for user in users
    ]


async def test_a_run_that_reads_a_change_refreshes_each_user_citing_older_text_once(
    engine: AsyncEngine, run_id: str, database: Engine
):
    source_id = await _cite(engine, run_id, Site(OLD))
    await _read(engine, _run_of(database, str(uuid4())), Site(NEW))
    sent = _refreshes(database)

    checked = await _check(
        engine, database, _checker(engine, httpx.MockTransport(Site(NEW))), source_id
    )

    assert [version for version, _ in _versions(database)] == [1, 2]
    assert sent == [{"userId": USER, "sourceId": str(source_id)}]
    assert _retries(database) == [(f"{USER}:{source_id}", {"attempts": 0}, True)]
    assert checked is not None
    assert checked.state["status"] == ResearchSourceCheckStatus.unchanged
    assert _refreshes(database) == sent


async def test_a_check_after_a_run_read_a_change_asks_without_the_etag_it_kept(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD, etag='"v1"')
    source_id = await _cite(engine, run_id, site)
    checker = _checker(engine, httpx.MockTransport(site))
    await _check(engine, database, checker, source_id)
    await _read(engine, _run_of(database, USER), Site(NEW))

    back = await _check(engine, database, checker, source_id)

    assert "If-None-Match" not in site.asked[-1].headers
    assert back is not None
    assert back.state["status"] == ResearchSourceCheckStatus.changed
    [(_, first), _, (_, third)] = _versions(database)
    assert third == first


async def test_a_user_who_cites_only_a_search_result_of_a_changed_source_gets_no_refresh(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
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
                " run AS (INSERT INTO runs (id, thread_id, client_id, status, input)"
                " SELECT 'search-run', id, 'app', 'finished', '{}' FROM thread)"
                " INSERT INTO research_reads (run_id, source_id, version, found_by,"
                " cited) SELECT 'search-run', :source, version, 'agent', true"
                " FROM version"
            ),
            {"user": searcher, "source": source_id},
        )
    site.page = NEW

    await _check(
        engine, database, _checker(engine, httpx.MockTransport(site)), source_id
    )

    assert _refreshes(database) == [{"userId": USER, "sourceId": str(source_id)}]
    async with engine.begin() as connection:
        assert not await create_refresh(connection, searcher, source_id)


async def test_a_user_whose_quiz_alone_cites_a_changed_source_gets_no_refresh(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    quizzer = uuid4()
    with database.begin() as connection:
        connection.execute(
            text(
                "WITH thread AS (INSERT INTO threads (user_id, kind)"
                " VALUES (:user, 'research') RETURNING id),"
                " run AS (INSERT INTO runs (id, thread_id, client_id, status, input)"
                " SELECT 'quiz-run', id, 'app', 'pending', '{}' FROM thread)"
                " INSERT INTO research_reads (run_id, source_id, version, found_by)"
                " VALUES ('quiz-run', :source, 1, 'agent')"
            ),
            {"user": quizzer, "source": source_id},
        )
        connection.execute(
            text(
                "WITH quiz AS (INSERT INTO quizzes (id, user_id, run_id, topic, type)"
                " VALUES (gen_random_uuid(), :user, 'quiz-run', 'Pods', 'quick')"
                " RETURNING id),"
                " question AS (INSERT INTO quiz_questions (quiz_id, question_number,"
                " format, question) SELECT id, 1, 'multiple_choice', 'What runs?'"
                " FROM quiz RETURNING quiz_id)"
                " INSERT INTO quiz_citations (quiz_id, question_number, source_id,"
                " version, line_start, line_end)"
                " SELECT quiz_id, 1, :source, 1, 1, 1 FROM question"
            ),
            {"user": quizzer, "source": source_id},
        )
    async with engine.connect() as connection:
        await update_run_end(
            connection,
            "quiz-run",
            None,
            "sothoth",
            RunEnd(
                status=RunStatus.finished,
                error_code=None,
                error=None,
                event=RunFinishedEvent(thread_id="t", run_id="quiz-run"),
                first_token_at=None,
                finished_at=datetime.now(UTC),
                answer="",
                model_usage=[],
                tool_usage=[],
            ),
            timedelta(days=7),
            pinned,
        )
    site.page = NEW

    await _check(
        engine, database, _checker(engine, httpx.MockTransport(site)), source_id
    )

    assert _refreshes(database) == [{"userId": USER, "sourceId": str(source_id)}]
    assert _retries(database) == [(f"{USER}:{source_id}", {"attempts": 0}, True)]
    async with engine.begin() as connection:
        assert not await create_refresh(connection, quizzer, source_id)


async def test_text_that_changes_back_is_a_new_version_of_the_old_snapshot_and_refreshes_no_one_citing_that_text(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    checker = _checker(engine, httpx.MockTransport(site))
    site.page = NEW
    await _check(engine, database, checker, source_id)
    site.page = OLD

    back = await _check(engine, database, checker, source_id)

    assert back is not None
    assert back.state["status"] == ResearchSourceCheckStatus.changed
    [(_, first), (_, second), (_, third)] = _versions(database)
    assert third == first != second
    assert len(_refreshes(database)) == 1


async def test_a_source_that_answers_not_modified_is_not_read_again(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD, etag='"v1"')
    source_id = await _cite(engine, run_id, site)
    checker = _checker(engine, httpx.MockTransport(site))

    first = await _check(engine, database, checker, source_id)
    second = await _check(engine, database, checker, source_id)

    assert first is not None and second is not None
    assert first.state["etag"] == '"v1"'
    assert site.asked[-1].headers["If-None-Match"] == '"v1"'
    assert second.state["status"] == ResearchSourceCheckStatus.unchanged
    assert second.state["etag"] == '"v1"'
    assert second.every == timedelta(days=20)


async def test_a_source_that_cant_be_read_is_checked_again_after_the_same_wait(
    engine: AsyncEngine, run_id: str, database: Engine
):
    source_id = await _cite(engine, run_id, Site(OLD))

    checked = await _check(
        engine,
        database,
        _checker(engine, httpx.MockTransport(lambda request: httpx.Response(404))),
        source_id,
    )

    assert checked is not None
    assert checked.state["status"] == ResearchSourceCheckStatus.unreadable
    assert checked.every == timedelta(days=7)


async def test_a_gone_source_is_no_longer_checked(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    with database.begin() as connection:
        connection.execute(text("DELETE FROM research_reads"))
        connection.execute(text("DELETE FROM research_sources"))

    checked = await _check(
        engine, database, _checker(engine, httpx.MockTransport(site)), source_id
    )

    assert checked is None
    with database.connect() as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM scheduled_jobs")).scalar()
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
