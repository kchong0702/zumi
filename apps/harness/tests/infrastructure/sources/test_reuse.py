import asyncio
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from src.core.config import SourcesSettings
from src.infrastructure.sources import SourceUnreadable
from tests.conftest import DATABASE_URL, USER
from tests.infrastructure.sources.test_reader import ARTICLE, _reader

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

PODS = "https://example.org/pods"
PAGES = {PODS: (200, "text/html", ARTICLE)}


def _run_of(database: Engine, user: str) -> UUID:
    """A new run of a new research thread of user"""
    run = uuid7()
    with database.begin() as connection:
        thread = connection.execute(
            text(
                "INSERT INTO threads (user_id, kind) "
                "VALUES (:user, 'research') RETURNING id"
            ),
            {"user": user},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO runs (id, thread_id, client_id, status, input) "
                "VALUES (:run, :thread, 'zumi-channel', 'running', '{}')"
            ),
            {"run": run, "thread": thread},
        )
    return run


async def test_a_snapshot_an_earlier_run_fetched_is_reused_without_the_web(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    asked: list[str] = []
    for wiki in ("a", "b"):
        (tmp_path / wiki).mkdir()
    fetched = await _reader(sessions, run_id, tmp_path / "a", PAGES, asked).read(
        PODS, from_user=True
    )
    later = _run_of(database, USER)

    read, newer = await _reader(sessions, later, tmp_path / "b", PAGES, asked).reuse(
        fetched.snapshot_id
    )

    assert asked == [PODS]
    assert read == fetched
    assert newer is None
    assert (tmp_path / f"b/sources/{fetched.snapshot_id}.md").exists()
    with database.connect() as connection:
        assert connection.execute(
            text(
                "SELECT source_id, version, read_at > :fetched FROM research_reads "
                "WHERE run_id = :run"
            ),
            {"run": later, "fetched": fetched.read_at},
        ).one() == (fetched.source_id, fetched.version, True)


async def test_a_source_reused_then_asked_for_again_is_not_fetched_again(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    asked: list[str] = []
    fetched = await _reader(sessions, run_id, tmp_path, PAGES, asked).read(
        PODS, from_user=False
    )
    reader = _reader(sessions, _run_of(database, USER), tmp_path, PAGES, asked)

    await reader.reuse(fetched.snapshot_id)
    again = await reader.read(PODS, from_user=False)

    assert asked == [PODS]
    assert again.snapshot_id == fetched.snapshot_id
    assert again.read_at > fetched.read_at


async def test_an_out_of_date_reuse_asked_for_again_is_fetched_again(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    old = await _reader(sessions, run_id, tmp_path, PAGES).read(PODS, False)
    changed = {PODS: (200, "text/html", ARTICLE.replace(b"2015", b"2014"))}
    new = await _reader(sessions, _run_of(database, USER), tmp_path, changed).read(
        PODS, False
    )
    asked: list[str] = []
    reader = _reader(sessions, _run_of(database, USER), tmp_path, changed, asked)

    await reader.reuse(old.snapshot_id)
    again = await reader.read(PODS, from_user=False)

    assert asked == [PODS]
    assert (again.snapshot_id, again.version) == (new.snapshot_id, new.version)


async def test_another_users_snapshot_is_never_reused(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    fetched = await _reader(sessions, run_id, tmp_path, PAGES).read(
        PODS, from_user=False
    )
    reader = _reader(sessions, _run_of(database, str(uuid4())), tmp_path, PAGES)

    with pytest.raises(SourceUnreadable):
        await reader.reuse(fetched.snapshot_id)


async def test_a_later_version_of_the_source_with_other_text_is_reported(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    fetched = await _reader(sessions, run_id, tmp_path, PAGES).read(
        PODS, from_user=False
    )
    changed = await _reader(
        sessions,
        _run_of(database, USER),
        tmp_path,
        {PODS: (200, "text/html", ARTICLE.replace(b"2015", b"2014"))},
    ).read(PODS, from_user=False)

    read, newer = await _reader(
        sessions, _run_of(database, USER), tmp_path, PAGES
    ).reuse(fetched.snapshot_id)

    assert read.text == fetched.text
    assert newer is not None
    assert (changed.version, newer.version, newer.snapshot_id) == (
        2,
        2,
        changed.snapshot_id,
    )


async def test_the_latest_read_of_a_snapshot_is_the_one_reused(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    for wiki in ("a", "b", "c"):
        (tmp_path / wiki).mkdir()
    fetched = await _reader(sessions, run_id, tmp_path / "a", PAGES).read(
        PODS, from_user=False
    )
    later = await _reader(
        sessions, _run_of(database, USER), tmp_path / "b", PAGES
    ).read(PODS, from_user=False)

    read, newer = await _reader(
        sessions, _run_of(database, USER), tmp_path / "c", PAGES
    ).reuse(fetched.snapshot_id)

    assert read == later
    assert newer is None
    assert later.read_at > fetched.read_at
    assert later.version == fetched.version == 1


async def test_text_that_changes_back_is_a_new_version_of_the_old_snapshot(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    changed = {PODS: (200, "text/html", ARTICLE.replace(b"2015", b"2014"))}
    first = await _reader(sessions, run_id, tmp_path, PAGES).read(PODS, False)
    second = await _reader(sessions, _run_of(database, USER), tmp_path, changed).read(
        PODS, False
    )
    back = await _reader(sessions, _run_of(database, USER), tmp_path, PAGES).read(
        PODS, False
    )

    _, newer = await _reader(sessions, _run_of(database, USER), tmp_path, PAGES).reuse(
        first.snapshot_id
    )

    assert [read.version for read in (first, second, back)] == [1, 2, 3]
    assert back.snapshot_id == first.snapshot_id != second.snapshot_id
    assert newer is None


async def test_a_snippet_is_a_version_never_compared_as_the_sources_text(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    fetched = await _reader(sessions, run_id, tmp_path, PAGES).read(PODS, False)
    later = _reader(sessions, _run_of(database, USER), tmp_path, PAGES)
    await later.record_snippet(PODS, "Pods", "A pod runs…")
    await later.record_snippet(PODS, "Pods", "A pod runs…")

    again = await later.read(PODS, False)
    _, newer = await _reader(sessions, _run_of(database, USER), tmp_path, PAGES).reuse(
        fetched.snapshot_id
    )

    assert again.version == fetched.version == 1
    assert newer is None
    with database.connect() as connection:
        assert connection.execute(
            text("SELECT version FROM research_source_versions ORDER BY version")
        ).scalars().all() == [1, 2]


async def test_two_runs_adding_versions_at_once_get_one_each(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    await _reader(sessions, run_id, tmp_path, PAGES).read(PODS, False)

    reads = await asyncio.gather(
        *(
            _reader(
                sessions,
                _run_of(database, USER),
                tmp_path,
                {PODS: (200, "text/html", ARTICLE.replace(b"2015", year))},
            ).read(PODS, False)
            for year in (b"2013", b"2014")
        )
    )

    assert sorted(read.version for read in reads) == [2, 3]


async def test_page_notes_are_written_once_and_reused_without_the_note_model(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    noted: list[str] = []
    settings = SourcesSettings(page_chars=80)

    async def write_note(page: str) -> str | None:
        noted.append(page)
        return f"Covers {page.split()[0]}."

    async def never(page: str) -> str | None:
        pytest.fail("a kept snapshot's pages are not noted again")

    fetched = await _reader(
        sessions, run_id, tmp_path, PAGES, settings=settings, write_note=write_note
    ).read(PODS, from_user=True)
    reader = _reader(
        sessions,
        _run_of(database, USER),
        tmp_path,
        PAGES,
        settings=settings,
        write_note=never,
    )
    reused, _ = await reader.reuse(fetched.snapshot_id)
    fetched_again = await reader.read(PODS, from_user=False)

    assert len(noted) == 3
    assert [page.note for page in fetched.page_notes] == [
        "Covers Pods.",
        "Covers It.",
        "Covers spec.",
    ]
    assert reused.page_notes == fetched.page_notes
    assert fetched_again.page_notes == fetched.page_notes
