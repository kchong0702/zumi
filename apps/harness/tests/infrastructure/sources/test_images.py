import hashlib
import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import SourcesSettings
from src.infrastructure.sources import (
    SourceReader,
    SourceUnreadable,
    source_line,
    visuals_traced,
)
from tests.conftest import DATABASE_URL, USER
from tests.infrastructure.sources.test_reader import ARTICLE
from tests.infrastructure.sources.test_reuse import _run_of

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

FIXTURES = Path(__file__).parent / "fixtures"
"""Image library answers, as recorded"""

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'
"""The file the tests' Commons answer points at"""

SVG_ID = f"img_{hashlib.sha256(SVG).hexdigest()[:12]}"

FILE_URL = (
    "https://upload.wikimedia.org/wikipedia/commons/9/98/Tcp-handshake.svg?utm_source"
    "=commons.wikimedia.org&utm_campaign=imageinfo&utm_content=original"
)

SOURCE = (
    "Source: [Tcp-handshake](https://commons.wikimedia.org/wiki/File:Tcp-handshake.svg)"
    ", by 300px-Tcp-handshake.png: ??? derivative work: Snubcube (talk), CC BY-SA 3.0"
)
"""The Source line of the tests' Commons file"""


def _libraries(
    asked: list[str],
    commons: str = "commons_file.json",
    file_type: str = "image/svg+xml",
):
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.url.host == "commons.wikimedia.org":
            return httpx.Response(200, content=(FIXTURES / commons).read_bytes())
        if request.url.path == "/v1/images/":
            return httpx.Response(
                200, content=(FIXTURES / "openverse_search.json").read_bytes()
            )
        if request.url.host == "api.openverse.org":
            return httpx.Response(
                200, content=(FIXTURES / "openverse_image.json").read_bytes()
            )
        if request.url.path.endswith(".svg"):
            return httpx.Response(200, headers={"Content-Type": file_type}, content=SVG)
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"")

    return httpx.MockTransport(answer)


def _reader(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    transport: httpx.MockTransport,
) -> SourceReader:
    def no_captions(video: str, languages: object) -> None:
        raise AssertionError("no video is read")

    return SourceReader(
        sessions,
        run_id,
        SourcesSettings(),
        transport,
        no_captions,
        None,
        None,
        None,
        wiki,
        None,
    )


async def test_commons_finds_images_with_their_author_and_licence(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    asked: list[str] = []
    reader = _reader(sessions, run_id, tmp_path, _libraries(asked))

    found = await reader.find_images("commons", "TCP handshake", gif=True)

    assert [image.model_dump() for image in found] == [
        {
            "library": "commons",
            "image": "File:Tcp-handshake.svg",
            "title": "Tcp-handshake",
            "author": "300px-Tcp-handshake.png: ??? derivative work: Snubcube (talk)",
            "licence": "CC BY-SA 3.0",
            "page_url": "https://commons.wikimedia.org/wiki/File:Tcp-handshake.svg",
            "file_url": FILE_URL,
            "media_type": "image/svg+xml",
        }
    ]
    assert httpx.URL(asked[0]).params["gsrsearch"] == (
        "TCP handshake filemime:image/gif"
    )
    assert httpx.URL(asked[0]).params["gsrlimit"] == "10"


async def test_commons_too_busy_to_search_says_so(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    reader = _reader(
        sessions, run_id, tmp_path, _libraries([], commons="commons_busy.json")
    )

    with pytest.raises(SourceUnreadable) as failed:
        await reader.find_images("commons", "TCP handshake", gif=False)

    assert str(failed.value) == (
        "Wikimedia Commons answered: Search is currently too busy. Please try again "
        "later."
    )


async def test_openverse_finds_images_with_their_author_and_licence(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    asked: list[str] = []
    reader = _reader(sessions, run_id, tmp_path, _libraries(asked))

    found = await reader.find_images("openverse", "tcp handshake", gif=True)

    assert [(image.image, image.licence, image.author) for image in found] == [
        ("5f0f5cd9-1457-4c21-a9c0-29aabc3dc695", "CC BY-SA 2.0", "pmsyyz"),
        (
            "451d5f0a-e12a-4e67-ba5e-49f79c2a167b",
            "CC BY-SA 3.0",
            "300px-Tcp-handshake.png: ??? derivative work: Snubcube (talk)",
        ),
        ("879621d6-2daa-40b0-8960-717b7d3ad0ac", "CC BY-SA 2.0", "krunkwerke"),
    ]
    assert dict(httpx.URL(asked[0]).params) == {
        "q": "tcp handshake",
        "page_size": "10",
        "extension": "gif",
    }


async def test_a_saved_image_lands_in_the_wiki_and_the_ledger_with_its_source(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    reader = _reader(sessions, run_id, tmp_path, _libraries([]))

    read, path = await reader.save_image("commons", "File:Tcp-handshake.svg")

    assert path == tmp_path / "media" / f"{SVG_ID}.svg"
    assert path.read_bytes() == SVG
    assert source_line(read) == SOURCE
    with database.connect() as connection:
        assert [
            dict(row._mapping)
            for row in connection.execute(
                text(
                    "SELECT kind, address, snapshot_id, hash, title, author, licence, "
                    "text FROM research_reads "
                    "JOIN research_sources ON research_sources.id = source_id "
                    "JOIN research_source_versions USING (source_id, version) "
                    "JOIN research_snapshots ON research_snapshots.id = snapshot_id"
                )
            )
        ] == [
            {
                "kind": "image",
                "address": "https://commons.wikimedia.org/wiki/File:Tcp-handshake.svg",
                "snapshot_id": SVG_ID,
                "hash": hashlib.sha256(SVG).hexdigest(),
                "title": "Tcp-handshake",
                "author": "300px-Tcp-handshake.png: ??? derivative work: Snubcube "
                "(talk)",
                "licence": "CC BY-SA 3.0",
                "text": None,
            }
        ]


async def test_an_image_saved_from_a_page_is_no_version_of_its_text(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    page = "https://commons.wikimedia.org/wiki/File:Tcp-handshake.svg"
    libraries = _libraries([])

    def answer(request: httpx.Request) -> httpx.Response:
        if str(request.url) == page:
            return httpx.Response(
                200, headers={"Content-Type": "text/html"}, content=ARTICLE
            )
        return libraries.handler(request)

    site = httpx.MockTransport(answer)
    reader = _reader(sessions, run_id, tmp_path, site)
    read = await reader.read(page, False)
    await reader.save_image("commons", "File:Tcp-handshake.svg")

    again = await _reader(sessions, _run_of(database, USER), tmp_path, site).read(
        page, False
    )
    _, newer = await _reader(sessions, _run_of(database, USER), tmp_path, site).reuse(
        read.snapshot_id
    )

    assert again.version == read.version == 1
    assert newer is None
    with database.connect() as connection:
        assert connection.execute(
            text("SELECT version FROM research_source_versions ORDER BY version")
        ).scalars().all() == [1, 2]


async def test_a_file_that_is_no_image_is_not_saved(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    reader = _reader(sessions, run_id, tmp_path, _libraries([], file_type="text/html"))

    with pytest.raises(SourceUnreadable) as failed:
        await reader.save_image("openverse", "451d5f0a-e12a-4e67-ba5e-49f79c2a167b")

    assert str(failed.value).endswith(
        "is text/html, which isn't an image a note can show"
    )
    assert not (tmp_path / "media").exists()


async def test_a_saved_image_no_page_shows_is_taken_out_of_the_wiki(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    reader = _reader(sessions, run_id, tmp_path, _libraries([]))
    _, path = await reader.save_image("commons", "File:Tcp-handshake.svg")

    (tmp_path / "pods.md").write_text(f"![[{path.name}]]\n{SOURCE}\n")
    await reader.keep_cited_snapshots()
    assert path.exists()
    (tmp_path / "pods.md").write_text("# Pods\n")
    await reader.keep_cited_snapshots()
    assert not path.exists()


async def _check(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, wiki: Path, page: str
) -> dict[str, list[str]]:
    (wiki / "pods.md").write_text(page)
    return await visuals_traced(
        sessions,
        run_id,
        SourcesSettings(),
        _libraries([]),
        wiki,
        {"pods.md": ""},
        (),
    )


async def test_a_saved_image_shown_with_its_source_line_passes(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    reader = _reader(sessions, run_id, tmp_path, _libraries([]))
    await reader.save_image("commons", "File:Tcp-handshake.svg")

    assert (
        await _check(
            sessions,
            run_id,
            tmp_path,
            f"# TCP\n\nThe handshake:\n\n![[{SVG_ID}.svg|300]]\n{SOURCE}\n",
        )
        == {}
    )


async def test_a_saved_image_without_its_source_line_fails(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    reader = _reader(sessions, run_id, tmp_path, _libraries([]))
    await reader.save_image("commons", "File:Tcp-handshake.svg")

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        f"![[{SVG_ID}.svg]]\nSource: Wikimedia Commons\n\n![[{SVG_ID}.svg]]\n",
    )

    assert failures == {
        "pods.md": [
            (
                f"it shows {SVG_ID} without its Source line right under it, which must "
                f"be: {SOURCE}"
            )
        ]
        * 2
    }


@pytest.mark.parametrize(
    ("page", "reason"),
    [
        (
            "![[img_000000000000.gif]]\nSource: me\n",
            (
                "it shows img_000000000000, which isn't an image you saved. Save one "
                "with save_image and show the file it saves"
            ),
        ),
        (
            f"See ![[{SVG_ID}.svg]] here.\n",
            (
                "it shows a saved image other than as ![[<its file>]] alone on its "
                f"line, its Source line right under it: See ![[{SVG_ID}.svg]] here."
            ),
        ),
        (
            f"![TCP](media/{SVG_ID}.svg)\n",
            (
                "it shows a saved image other than as ![[<its file>]] alone on its "
                f"line, its Source line right under it: ![TCP](media/{SVG_ID}.svg)"
            ),
        ),
    ],
)
async def test_a_saved_image_shown_another_way_fails(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    page: str,
    reason: str,
):
    assert await _check(sessions, run_id, tmp_path, page) == {"pods.md": [reason]}


async def test_an_image_whose_library_wrote_line_breaks_passes_with_its_source_line(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    libraries = _libraries([])

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.openverse.org":
            image = json.loads((FIXTURES / "openverse_image.json").read_bytes())
            return httpx.Response(
                200,
                json={
                    **image,
                    "title": "TCP\nhandshake ",
                    "creator": "Snub\r\ncube",
                    "license_version": "3.0\n",
                },
            )
        return libraries.handle_request(request)

    reader = _reader(sessions, run_id, tmp_path, httpx.MockTransport(answer))
    read, path = await reader.save_image(
        "openverse", "451d5f0a-e12a-4e67-ba5e-49f79c2a167b"
    )

    assert source_line(read) == (
        "Source: [TCP handshake](https://commons.wikimedia.org/w/index.php?curid="
        "11680600), by Snub cube, CC BY-SA 3.0"
    )
    assert (
        await _check(
            sessions, run_id, tmp_path, f"![[{path.name}]]\n{source_line(read)}\n"
        )
        == {}
    )
