import asyncio
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import SourcesSettings
from tests.conftest import DATABASE_URL, USER
from tests.infrastructure.sources.test_reader import SCOPE, _reader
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
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    noted: list[str] = []

    async def first(page: str) -> str | None:
        return None if page.startswith("It") else f"Covers\n {page.split()[0]}.\x00"

    async def second(page: str) -> str | None:
        noted.append(page)
        return "Covers It."

    fetched = await _reader(
        engine, run_id, tmp_path, PAGES, settings=SETTINGS, write_note=first
    ).read(PODS, SCOPE, "call-1", from_user=True)
    again = await _reader(
        engine,
        _run_of(database, USER),
        tmp_path,
        PAGES,
        settings=SETTINGS,
        write_note=second,
    ).read(PODS, "scope-b", "call-2", from_user=False)

    assert [page.note for page in fetched.pages] == [
        "Covers Pods.",
        None,
        "Covers spec.",
    ]
    assert [page.split()[0] for page in noted] == ["It"]
    assert [page.note for page in again.pages] == [
        "Covers Pods.",
        "Covers It.",
        "Covers spec.",
    ]


async def test_only_the_first_max_noted_pages_are_noted_even_by_a_later_fetch(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    noted: list[str] = []
    settings = SourcesSettings(page_chars=80, max_noted_pages=2)

    async def write_note(page: str) -> str | None:
        noted.append(page)
        return f"Covers {page.split()[0]}."

    fetched = await _reader(
        engine, run_id, tmp_path, PAGES, settings=settings, write_note=write_note
    ).read(PODS, SCOPE, "call-1", from_user=True)
    await _reader(
        engine,
        _run_of(database, USER),
        tmp_path,
        PAGES,
        settings=settings,
        write_note=write_note,
    ).read(PODS, "scope-b", "call-2", from_user=False)

    assert [(page.start, page.note) for page in fetched.pages] == [
        (1, "Covers Pods."),
        (4, "Covers It."),
        (7, None),
    ]
    assert len(noted) == 2


async def test_a_page_note_is_written_from_at_most_page_chars_characters(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    noted: list[str] = []
    notes = "https://example.org/notes.txt"

    async def write_note(page: str) -> str | None:
        noted.append(page)
        return "Covers letters."

    await _reader(
        engine,
        run_id,
        tmp_path,
        {notes: (200, "text/plain", b"a" * 200 + b"\nb\nc\n")},
        settings=SETTINGS,
        write_note=write_note,
    ).read(notes, SCOPE, "call-1", from_user=True)

    assert noted == ["a" * 80, "b\nc"]


async def test_a_text_read_twice_at_once_is_noted_once(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    noted: list[str] = []

    async def write_note(page: str) -> str | None:
        noted.append(page)
        await asyncio.sleep(0)
        return f"Covers {page.split()[0]}."

    reader = _reader(
        engine, run_id, tmp_path, PAGES, settings=SETTINGS, write_note=write_note
    )
    first, second = await asyncio.gather(
        reader.read(PODS, SCOPE, "call-1", from_user=True),
        reader.read(PODS, "scope-b", "call-2", from_user=False),
    )

    assert len(noted) == 3
    assert first.pages == second.pages
    assert [page.note for page in second.pages] == [
        "Covers Pods.",
        "Covers It.",
        "Covers spec.",
    ]


async def test_a_read_cancelled_while_its_pages_are_noted_leaves_the_notes_to_others(
    engine: AsyncEngine, run_id: str, tmp_path: Path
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
        engine, run_id, tmp_path, PAGES, settings=SETTINGS, write_note=write_note
    )
    cancelled = asyncio.create_task(reader.read(PODS, SCOPE, "call-1", from_user=True))
    await started.wait()
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    finish.set()
    read = await reader.read(PODS, "scope-b", "call-2", from_user=False)

    assert len(noted) == 3
    assert [page.note for page in read.pages] == [
        "Covers Pods.",
        "Covers It.",
        "Covers spec.",
    ]
