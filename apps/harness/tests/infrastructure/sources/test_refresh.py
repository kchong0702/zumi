from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine
from youtube_transcript_api import FetchedTranscript

from src.core.config import SourceRefreshSettings, SourcesSettings
from src.infrastructure.persistence import (
    SourceCheckStatus,
    create_or_update_source_check,
)
from src.infrastructure.sources import (
    CheckMethod,
    SourceChecker,
    SourceReader,
    moved_citations,
    outdated_claims,
)
from tests.conftest import DATABASE_URL, USER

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
        if self.etag is not None and request.headers.get("if-none-match") == self.etag:
            return httpx.Response(304, headers={"ETag": self.etag})
        return httpx.Response(
            200,
            headers={
                "Content-Type": "text/html",
                **({} if self.etag is None else {"ETag": self.etag}),
            },
            content=self.page,
        )


def _no_captions(video: str, languages: Sequence[str]) -> FetchedTranscript:
    raise AssertionError("no video is read")


async def _cite(engine: AsyncEngine, run_id: str, site: Site, url: str = PAGE) -> str:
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
    ).read(url, "scope-1", "call-1", from_user=False)
    return str(read.source_id)


def _checker(engine: AsyncEngine, site: Site) -> SourceChecker:
    return SourceChecker(
        engine,
        SourcesSettings(),
        SourceRefreshSettings(first_check_days=7, max_check_days=20),
        httpx.MockTransport(site),
        _no_captions,
    )


async def test_an_unchanged_source_waits_twice_as_long_for_each_next_check(
    engine: AsyncEngine, run_id: str
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    checker = _checker(engine, site)

    first = await checker.check(UUID(USER), source_id)
    second = await checker.check(UUID(USER), source_id)
    third = await checker.check(UUID(USER), source_id)

    assert first is not None and second is not None and third is not None
    assert [check.status for check, _ in (first, second, third)] == [
        SourceCheckStatus.unchanged
    ] * 3
    assert [check.interval_days for check, _ in (first, second, third)] == [14, 20, 20]
    check, decided_by = first
    assert decided_by == CheckMethod.same_file
    assert check.next_check_at - check.checked_at == timedelta(days=14)


async def test_a_server_that_answers_not_modified_is_not_read_again(
    engine: AsyncEngine, run_id: str
):
    site = Site(OLD, etag='"v1"')
    source_id = await _cite(engine, run_id, site)

    checked = await _checker(engine, site).check(UUID(USER), source_id)

    assert checked is not None
    assert checked[1] == CheckMethod.not_modified
    assert site.asked[-1].headers["if-none-match"] == '"v1"'


async def test_a_new_file_with_the_same_text_is_unchanged(
    engine: AsyncEngine, run_id: str
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    site.page = OLD.replace(b"<body>", b"<body><!-- ad 42 -->")

    checked = await _checker(engine, site).check(UUID(USER), source_id)

    assert checked is not None
    assert checked[0].status == SourceCheckStatus.unchanged
    assert checked[1] == CheckMethod.text


async def test_the_same_file_is_unchanged_whatever_read_its_text(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    with database.begin() as connection:
        connection.execute(
            text("UPDATE source_reads SET extractor = 'trafilatura 0.1'")
        )

    checked = await _checker(engine, site).check(UUID(USER), source_id)

    assert checked is not None
    assert checked[0].status == SourceCheckStatus.unchanged
    assert checked[1] == CheckMethod.same_file


async def test_a_changed_source_is_due_a_refresh_now_with_its_new_id(
    engine: AsyncEngine, run_id: str
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    site.page = NEW
    checker = _checker(engine, site)

    checked = await checker.check(UUID(USER), source_id)

    assert checked is not None
    check, decided_by = checked
    assert decided_by == CheckMethod.text
    assert check.status == SourceCheckStatus.changed
    assert check.changed_to not in (None, source_id)
    assert check.next_check_at == check.checked_at
    due = await checker.due(UUID(USER), 10)
    assert [(item.source_id, item.status) for item in due] == [
        (source_id, SourceCheckStatus.changed)
    ]


@pytest.mark.parametrize(
    "url", ["https://arxiv.org/abs/2401.01234v2", f"asset:{'a1' * 32}"]
)
async def test_a_version_the_address_pins_is_never_fetched(
    engine: AsyncEngine, run_id: str, database: Engine, url: str
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    with database.begin() as connection:
        connection.execute(text("UPDATE source_reads SET url = :url"), {"url": url})
    asked = len(site.asked)

    checked = await _checker(engine, site).check(UUID(USER), source_id)

    assert checked is not None
    assert checked[1] == CheckMethod.pinned
    assert len(site.asked) == asked


async def test_a_source_that_cant_be_read_is_checked_again_after_the_same_wait(
    engine: AsyncEngine, run_id: str
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)

    checked = await SourceChecker(
        engine,
        SourcesSettings(),
        SourceRefreshSettings(first_check_days=7),
        httpx.MockTransport(lambda request: httpx.Response(404)),
        _no_captions,
    ).check(UUID(USER), source_id)

    assert checked is not None
    assert checked[0].status == SourceCheckStatus.unreadable
    assert checked[0].interval_days == 7
    assert checked[1] is None


async def test_a_cited_source_is_first_due_a_week_after_its_fetch(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    checker = _checker(engine, site)
    assert await checker.due(UUID(USER), 10) == []

    with database.begin() as connection:
        connection.execute(
            text("UPDATE source_reads SET fetched_at = :at"),
            {"at": datetime.now(UTC) - timedelta(days=8)},
        )
    due = await checker.due(UUID(USER), 10)

    assert [(item.source_id, item.url, item.status) for item in due] == [
        (source_id, PAGE, None)
    ]


async def test_a_source_no_note_cites_is_never_checked(
    engine: AsyncEngine, run_id: str, database: Engine
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    with database.begin() as connection:
        connection.execute(text("UPDATE source_reads SET text = NULL"))

    assert await _checker(engine, site).check(UUID(USER), source_id) is None


async def test_a_read_keeps_its_servers_validators_and_its_raw_files_hash(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    await _cite(engine, run_id, Site(OLD, etag='"v1"'))

    with database.connect() as connection:
        kept = connection.execute(
            text("SELECT etag, raw_sha256 FROM source_reads")
        ).one()

    assert kept.etag == '"v1"'
    assert kept.raw_sha256 is not None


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
        outdated_claims(page, "src_aaaaaaaaaaaa"), "src_aaaaaaaaaaaa"
    )

    assert marked == (
        "- ==[outdated] Pods run containers [src_aaaaaaaaaaaa:1].== "
        "They share a network [src_bbbbbbbbbbbb:2].\n"
    )


async def test_an_outdated_snapshot_changes_only_when_its_source_leaves_the_text_it_was_refreshed_to(
    engine: AsyncEngine, run_id: str
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    site.page = NEW
    checker = _checker(engine, site)
    changed = await checker.check(UUID(USER), source_id)
    assert changed is not None
    await create_or_update_source_check(
        engine,
        changed[0].model_copy(update={"status": SourceCheckStatus.outdated}),
    )

    still = await checker.check(UUID(USER), source_id)
    site.page = NEW.replace(b"one IP address", b"two IP addresses")
    again = await checker.check(UUID(USER), source_id)

    assert still is not None and again is not None
    assert (still[0].status, still[0].changed_to) == (
        SourceCheckStatus.outdated,
        changed[0].changed_to,
    )
    assert still[0].next_check_at > still[0].checked_at
    assert again[0].status == SourceCheckStatus.changed
    assert again[0].changed_to not in (None, source_id, changed[0].changed_to)
