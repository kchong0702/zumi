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
