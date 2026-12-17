from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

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


def _run_of(database: Engine, user: str) -> str:
    """A new run of a new research thread of user"""
    run = str(uuid4())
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
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    asked: list[str] = []
    for wiki in ("a", "b"):
        (tmp_path / wiki).mkdir()
    fetched = await _reader(engine, run_id, tmp_path / "a", PAGES, asked).read(
        PODS, from_user=True
    )
    later = _run_of(database, USER)

    read, latest = await _reader(engine, later, tmp_path / "b", PAGES, asked).reuse(
        fetched.snapshot_id
    )

    assert asked == [PODS]
    assert read == latest == fetched
    assert (tmp_path / f"b/sources/{fetched.snapshot_id}.md").exists()
    with database.connect() as connection:
        assert (
            connection.execute(
                text("SELECT snapshot_id FROM research_reads WHERE run_id = :run"),
                {"run": later},
            ).scalar_one()
            == fetched.snapshot_id
        )


async def test_a_source_reused_then_asked_for_again_is_not_fetched_again(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    asked: list[str] = []
    fetched = await _reader(engine, run_id, tmp_path, PAGES, asked).read(
        PODS, from_user=False
    )
    reader = _reader(engine, _run_of(database, USER), tmp_path, PAGES, asked)

    await reader.reuse(fetched.snapshot_id)
    again = await reader.read(PODS, from_user=False)

    assert asked == [PODS]
    assert again.snapshot_id == fetched.snapshot_id
    assert again.read_at > fetched.read_at


async def test_another_users_snapshot_is_never_reused(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    fetched = await _reader(engine, run_id, tmp_path, PAGES).read(PODS, from_user=False)
    reader = _reader(engine, _run_of(database, str(uuid4())), tmp_path, PAGES)

    with pytest.raises(SourceUnreadable):
        await reader.reuse(fetched.snapshot_id)


async def test_a_later_read_of_the_address_that_found_other_text_is_reported(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    fetched = await _reader(engine, run_id, tmp_path, PAGES).read(PODS, from_user=False)
    changed = await _reader(
        engine,
        _run_of(database, USER),
        tmp_path,
        {PODS: (200, "text/html", ARTICLE.replace(b"2015", b"2014"))},
    ).read(PODS, from_user=False)

    read, latest = await _reader(
        engine, _run_of(database, USER), tmp_path, PAGES
    ).reuse(fetched.snapshot_id)

    assert read.text == fetched.text
    assert latest == changed


async def test_the_latest_read_of_a_snapshot_is_the_one_reused(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    for wiki in ("a", "b", "c"):
        (tmp_path / wiki).mkdir()
    fetched = await _reader(engine, run_id, tmp_path / "a", PAGES).read(
        PODS, from_user=False
    )
    later = await _reader(engine, _run_of(database, USER), tmp_path / "b", PAGES).read(
        PODS, from_user=False
    )

    read, latest = await _reader(
        engine, _run_of(database, USER), tmp_path / "c", PAGES
    ).reuse(fetched.snapshot_id)

    assert read == latest == later
    assert later.read_at > fetched.read_at


async def test_page_notes_are_written_once_and_reused_without_the_note_model(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    noted: list[str] = []
    settings = SourcesSettings(page_chars=80)

    async def write_note(page: str) -> str | None:
        noted.append(page)
        return f"Covers {page.split()[0]}."

    async def never(page: str) -> str | None:
        pytest.fail("a kept snapshot's pages are not noted again")

    fetched = await _reader(
        engine, run_id, tmp_path, PAGES, settings=settings, write_note=write_note
    ).read(PODS, from_user=True)
    reader = _reader(
        engine,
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
