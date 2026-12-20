import asyncio
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import SourcesSettings
from tests.conftest import DATABASE_URL, USER
from tests.infrastructure.sources.test_reader import _reader
from tests.infrastructure.sources.test_reuse import PAGES, PODS, _run_of

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SETTINGS = SourcesSettings(page_chars=80)
"""Pages small enough that the article has three"""


async def test_a_later_fetch_notes_only_the_pages_an_earlier_one_has_no_note_on(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    noted: list[str] = []

    async def first(page: str) -> str | None:
        return None if page.startswith("It") else f"Covers\n {page.split()[0]}.\x00"

    async def second(page: str) -> str | None:
        noted.append(page)
        return "Covers It."

    fetched = await _reader(
        sessions, run_id, tmp_path, PAGES, settings=SETTINGS, write_note=first
    ).read(PODS, from_user=True)
    again = await _reader(
        sessions,
        _run_of(database, USER),
        tmp_path,
        PAGES,
        settings=SETTINGS,
        write_note=second,
    ).read(PODS, from_user=False)

    assert [page.note for page in fetched.page_notes] == [
        "Covers Pods.",
        None,
        "Covers spec.",
    ]
    assert [page.split()[0] for page in noted] == ["It"]
    assert [page.note for page in again.page_notes] == [
        "Covers Pods.",
        "Covers It.",
        "Covers spec.",
    ]


async def test_only_the_first_max_noted_pages_are_noted_even_by_a_later_fetch(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    noted: list[str] = []
    settings = SourcesSettings(page_chars=80, max_noted_pages=2)

    async def write_note(page: str) -> str | None:
        noted.append(page)
        return f"Covers {page.split()[0]}."

    fetched = await _reader(
        sessions, run_id, tmp_path, PAGES, settings=settings, write_note=write_note
    ).read(PODS, from_user=True)
    await _reader(
        sessions,
        _run_of(database, USER),
        tmp_path,
        PAGES,
        settings=settings,
        write_note=write_note,
    ).read(PODS, from_user=False)

    assert [(page.start, page.note) for page in fetched.page_notes] == [
        (1, "Covers Pods."),
        (4, "Covers It."),
        (7, None),
    ]
    assert len(noted) == 2


async def test_a_page_note_is_written_from_at_most_page_chars_characters(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    noted: list[str] = []
    notes = "https://example.org/notes.txt"

    async def write_note(page: str) -> str | None:
        noted.append(page)
        return "Covers letters."

    await _reader(
        sessions,
        run_id,
        tmp_path,
        {notes: (200, "text/plain", b"a" * 200 + b"\nb\nc\n")},
        settings=SETTINGS,
        write_note=write_note,
    ).read(notes, from_user=True)

    assert noted == ["a" * 80, "b\nc"]


async def test_a_text_read_twice_at_once_is_noted_once(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    noted: list[str] = []

    async def write_note(page: str) -> str | None:
        noted.append(page)
        await asyncio.sleep(0)
        return f"Covers {page.split()[0]}."

    reader = _reader(
        sessions, run_id, tmp_path, PAGES, settings=SETTINGS, write_note=write_note
    )
    first, second = await asyncio.gather(
        reader.read(PODS, from_user=True),
        reader.read(PODS, from_user=False),
    )

    assert len(noted) == 3
    assert first.page_notes == second.page_notes
    assert [page.note for page in second.page_notes] == [
        "Covers Pods.",
        "Covers It.",
        "Covers spec.",
    ]


async def test_a_read_cancelled_while_its_pages_are_noted_leaves_the_notes_to_others(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    noted: list[str] = []
    started = asyncio.Event()
    finish = asyncio.Event()

    async def write_note(page: str) -> str | None:
        noted.append(page)
        started.set()
        await finish.wait()
        return f"Covers {page.split()[0]}."

    reader = _reader(
        sessions, run_id, tmp_path, PAGES, settings=SETTINGS, write_note=write_note
    )
    cancelled = asyncio.create_task(reader.read(PODS, from_user=True))
    await started.wait()
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    finish.set()
    read = await reader.read(PODS, from_user=False)

    assert len(noted) == 3
    assert [page.note for page in read.page_notes] == [
        "Covers Pods.",
        "Covers It.",
        "Covers spec.",
    ]


async def test_noting_a_cancelled_read_left_stops_when_the_reader_closes(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    stopped: list[str] = []
    started = asyncio.Event()

    async def write_note(page: str) -> str | None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(page.split()[0])

    reader = _reader(
        sessions, run_id, tmp_path, PAGES, settings=SETTINGS, write_note=write_note
    )
    cancelled = asyncio.create_task(reader.read(PODS, from_user=True))
    await started.wait()
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    left = list(stopped)

    await reader.aclose()

    assert left == []
    assert sorted(stopped) == ["It", "Pods", "spec"]
