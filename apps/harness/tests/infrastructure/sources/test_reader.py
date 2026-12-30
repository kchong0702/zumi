import hashlib
import json
import os
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from uuid import UUID
from zipfile import ZipFile

import httpx
import pytest
import yaml
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from youtube_transcript_api import FetchedTranscript, FetchedTranscriptSnippet

from src.clients.errors import UploadUnreadable
from src.core.config import SourcesSettings
from src.features.sources.enums import SourceKind
from src.infrastructure.sources import (
    PublicTransport,
    SourceReader,
    SourceUnreadable,
)
from src.infrastructure.sources.fetch import download
from src.infrastructure.sources.lines import source_id, text_sha256
from src.infrastructure.sources.reader import WriteNote
from src.infrastructure.sources.sandboxed import document_lines, rendered_page
from tests.conftest import DATABASE_URL
from tests.infrastructure.sources.conftest import DockerSandbox, FakeSandbox, started

DOCLING_CONTAINER = os.environ.get("ZUMI_HARNESS_TEST_DOCLING_CONTAINER", "")
"""A running container with Docling, standing in for the extraction sandbox"""

CHROMIUM_CONTAINER = os.environ.get("ZUMI_HARNESS_TEST_CHROMIUM_CONTAINER", "")
"""A running container with chromium-headless-shell, standing in for the
extraction sandbox"""

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

ARTICLE = b"""<html><head><title>Pods</title>
<link rel="canonical" href="/pods"></head><body><article>
<h1>Pods</h1>
<p>A pod runs one or more containers. Dr. Smith wrote the first one in 2015! It
shares a network.</p>
<p>Energy is <span class="katex"><span class="katex-mathml"><math><semantics><mrow>
</mrow><annotation encoding="application/x-tex">E = mc^2</annotation></semantics>
</math></span><span class="katex-html" aria-hidden="true">E=mc2</span></span> here.</p>
<table><tr><th>Field</th><th>Meaning</th></tr><tr><td>spec</td><td>What you want</td>
</tr></table>
<pre><code>kind: Pod
  name: web</code></pre>
</article></body></html>"""

ARTICLE_LINES = [
    "Pods",
    "A pod runs one or more containers.",
    "Dr. Smith wrote the first one in 2015!",
    "It shares a network.",
    "Energy is $E = mc^2$ here.",
    "Field | Meaning",
    "spec | What you want",
    "kind: Pod",
    "  name: web",
]

CODE = "import os\n\n\ndef main():\n    return os.sep\n"

WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

BLOCKS = {
    "pages": 1,
    "blocks": [
        {"kind": "text", "text": "Attention is all you need. It says so."},
        {"kind": "formula", "text": "\\mathrm{softmax}(QK^T)V"},
        {"kind": "table", "rows": [["Model", "BLEU"], ["Big", "28.4"]]},
    ],
}


class Kept:
    def __init__(self) -> None:
        self.files: list[tuple[str, str, bytes, bool]] = []

    async def __call__(
        self, sha256: str, media_type: str, content: bytes, from_user: bool
    ) -> str:
        self.files.append((sha256, media_type, content, from_user))
        return f"https://zumi.test/api/sources/{sha256}"


class Uploads:
    def __init__(self, files: dict[str, tuple[str, bytes]]) -> None:
        self.files = files
        self.asked: list[tuple[str, int]] = []

    async def __call__(self, sha256: str, max_bytes: int) -> tuple[str, bytes]:
        self.asked.append((sha256, max_bytes))
        if sha256 not in self.files:
            raise UploadUnreadable(f"asset:{sha256} isn't a file this user uploaded")
        return self.files[sha256]


def _site(pages: dict[str, tuple[int, str, bytes]], asked: list[str]):
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        status, media_type, content = pages[str(request.url)]
        if status in (301, 302):
            return httpx.Response(status, headers={"Location": content.decode()})
        return httpx.Response(
            status, headers={"Content-Type": media_type}, content=content
        )

    return httpx.MockTransport(answer)


def _captions(video: str, languages: Sequence[str]) -> FetchedTranscript:
    return FetchedTranscript(
        snippets=[
            FetchedTranscriptSnippet(text="Hello and welcome.", start=0.0, duration=2),
            FetchedTranscriptSnippet(text="  ", start=2.0, duration=1),
            FetchedTranscriptSnippet(
                text="Pods run\ncontainers.", start=3725.4, duration=2
            ),
        ],
        video_id=video,
        language="English",
        language_code="en",
        is_generated=False,
    )


def _reader(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    pages: dict[str, tuple[int, str, bytes]],
    asked: list[str] | None = None,
    sandbox: FakeSandbox | DockerSandbox | None = None,
    kept: Kept | None = None,
    settings: SourcesSettings | None = None,
    uploads: Uploads | None = None,
    write_note: WriteNote | None = None,
) -> SourceReader:
    return SourceReader(
        sessions,
        run_id,
        settings or SourcesSettings(),
        _site(pages, [] if asked is None else asked),
        _captions,
        None if sandbox is None else started(sandbox),
        kept,
        uploads,
        wiki,
        write_note,
    )


def _ledger(database: Engine) -> list[dict[str, object]]:
    with database.connect() as connection:
        return [
            dict(row._mapping)
            for row in connection.execute(
                text(
                    "SELECT kind, address, normalized_address, version, "
                    "snapshot_id, hash, found_by FROM research_reads "
                    "JOIN research_sources ON research_sources.id = source_id "
                    "JOIN research_source_versions USING (source_id, version) "
                    "JOIN research_snapshots ON research_snapshots.id = snapshot_id "
                    "ORDER BY research_reads.id"
                )
            )
        ]


def _snapshot(wiki: Path, source_id: str) -> tuple[dict[str, object], list[str]]:
    _, front, body = (
        (wiki / "sources" / f"{source_id}.md").read_text().split("---\n", 2)
    )
    return yaml.safe_load(front), body.strip("\n").split("\n")


async def test_a_page_becomes_a_snapshot_whose_numbered_lines_name_its_sentences(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    kept = Kept()
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {"https://example.org/pods?utm_source=feed": (200, "text/html", ARTICLE)},
        kept=kept,
    )

    read = await reader.read(
        "https://example.org/pods?utm_source=feed#top", from_user=False
    )

    sha256 = hashlib.sha256("\n".join(ARTICLE_LINES).encode()).hexdigest()
    assert read.snapshot_id == f"src_{sha256[:12]}"
    assert read.text == "\n".join(ARTICLE_LINES)
    front, body = _snapshot(tmp_path, read.snapshot_id)
    assert body == [f"[{n}] {line}" for n, line in enumerate(ARTICLE_LINES, start=1)]
    assert front == {
        "id": read.snapshot_id,
        "sha256": sha256,
        "kind": "page",
        "machine_read": [],
    }
    assert read.title == "Pods"
    assert kept.files == [
        (hashlib.sha256(ARTICLE).hexdigest(), "text/html", ARTICLE, False)
    ]
    assert read.file_id == hashlib.sha256(ARTICLE).hexdigest()
    assert _ledger(database) == [
        {
            "kind": "page",
            "address": "https://example.org/pods#top",
            "normalized_address": "https://example.org/pods",
            "version": 1,
            "snapshot_id": read.snapshot_id,
            "hash": sha256,
            "found_by": "agent",
        }
    ]


async def test_the_same_text_always_gets_the_same_id_and_lines(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    first = await _reader(sessions, run_id, tmp_path / "a", pages).read(
        "https://example.org/pods", from_user=False
    )
    again = await _reader(sessions, run_id, tmp_path / "b", pages).read(
        "https://example.org/pods", from_user=False
    )

    assert (first.snapshot_id, first.text) == (again.snapshot_id, again.text)


async def test_a_github_file_becomes_a_snapshot_numbered_by_its_lines(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {
            "https://raw.githubusercontent.com/acme/tool/main/src/run.py": (
                200,
                "text/plain",
                CODE.encode(),
            )
        },
    )

    read = await reader.read("https://github.com/acme/tool/blob/main/src/run.py", False)

    assert read.kind == "code"
    assert (
        read.normalized_address == "https://github.com/acme/tool/blob/main/src/run.py"
    )
    assert _snapshot(tmp_path, str(read.snapshot_id))[1] == [
        "[1] import os",
        "[2] ",
        "[3] ",
        "[4] def main():",
        "[5]     return os.sep",
    ]


async def test_a_youtube_video_becomes_a_snapshot_of_its_timed_captions(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    kept = Kept()
    reader = _reader(sessions, run_id, tmp_path, {}, kept=kept)

    read = await reader.read("https://youtu.be/dQw4w9WgXcQ?t=5", False)

    assert read.kind == "transcript"
    assert read.normalized_address == "https://youtu.be/dQw4w9WgXcQ?t=5"
    assert _snapshot(tmp_path, str(read.snapshot_id))[1] == [
        "[1] [0:00] Hello and welcome.",
        "[2] [1:02:05] Pods run containers.",
    ]
    assert json.loads(kept.files[0][2])[2] == {
        "text": "Pods run\ncontainers.",
        "start": 3725.4,
        "duration": 2,
    }


async def test_a_pdf_becomes_a_snapshot_read_by_docling_in_the_sandbox(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    sandbox = FakeSandbox({"blocks.json": json.dumps(BLOCKS).encode()})
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {"https://example.org/paper.pdf": (200, "application/pdf", b"%PDF-1.4 paper")},
        sandbox=sandbox,
    )

    read = await reader.read("https://example.org/paper.pdf", False)

    front, body = _snapshot(tmp_path, str(read.snapshot_id))
    assert body == [
        "[1] Attention is all you need.",
        "[2] It says so.",
        "[3] $$\\mathrm{softmax}(QK^T)V$$",
        "[4] Model | BLEU",
        "[5] Big | 28.4",
    ]
    assert front["kind"] == "pdf"
    assert front["machine_read"] == [3]
    assert b"%PDF-1.4 paper" in sandbox.uploaded.values()
    assert "blocks.json formulas" in sandbox.commands[0]


async def test_a_pdf_the_user_uploaded_becomes_a_snapshot_marked_theirs(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pdf = b"%PDF-1.4 slides"
    sha256 = hashlib.sha256(pdf).hexdigest()
    sandbox = FakeSandbox({"blocks.json": json.dumps(BLOCKS).encode()})
    uploads = Uploads({sha256: ("application/pdf", pdf)})
    kept = Kept()
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {},
        sandbox=sandbox,
        kept=kept,
        settings=SourcesSettings(upload_max_bytes=1000, upload_max_pages=30),
        uploads=uploads,
    )

    read = await reader.read(f"asset:{sha256}", True)

    assert str(read.text).split("\n")[:2] == [
        "Attention is all you need.",
        "It says so.",
    ]
    assert _snapshot(tmp_path, str(read.snapshot_id))[0]["kind"] == "pdf"
    assert uploads.asked == [(sha256, 1000)]
    assert pdf in sandbox.uploaded.values()
    assert sandbox.commands[0].endswith("blocks.json formulas 30) > /dev/null 2>&1")
    assert not kept.files
    assert _ledger(database) == [
        {
            "kind": "pdf",
            "address": f"asset:{sha256}",
            "normalized_address": f"asset:{sha256}",
            "version": 1,
            "snapshot_id": read.snapshot_id,
            "hash": read.hash,
            "found_by": "user",
        }
    ]


async def test_a_word_document_is_read_by_docling_with_no_page_limit(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    essay = b"PK\x03\x04 essay"
    sha256 = hashlib.sha256(essay).hexdigest()
    sandbox = FakeSandbox(
        {"blocks.json": json.dumps({**BLOCKS, "pages": None}).encode()}
    )
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {},
        sandbox=sandbox,
        settings=SourcesSettings(upload_max_pages=1),
        uploads=Uploads({sha256: (WORD, essay)}),
    )

    read = await reader.read(f"asset:{sha256}", True)

    front, body = _snapshot(tmp_path, str(read.snapshot_id))
    assert front["kind"] == "word"
    assert front["machine_read"] == []
    assert body[2] == "[3] $$\\mathrm{softmax}(QK^T)V$$"
    assert "docling_blocks.py source.docx blocks.json text" in sandbox.commands[0]


@pytest.mark.parametrize(
    ("media_type", "content", "lines"),
    [
        ("text/html", ARTICLE, ARTICLE_LINES),
        ("text/x-python", CODE.encode(), CODE.rstrip("\n").split("\n")),
    ],
)
async def test_an_uploaded_page_or_text_file_is_read_by_its_kind(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    media_type: str,
    content: bytes,
    lines: list[str],
):
    sha256 = hashlib.sha256(content).hexdigest()
    reader = _reader(
        sessions, run_id, tmp_path, {}, uploads=Uploads({sha256: (media_type, content)})
    )

    read = await reader.read(f"asset:{sha256}", True)

    assert str(read.text).split("\n") == lines


async def test_an_upload_with_more_pages_than_an_upload_may_have_is_refused(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pdf = b"%PDF-1.4 a long book"
    sha256 = hashlib.sha256(pdf).hexdigest()
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {},
        sandbox=FakeSandbox(
            {"blocks.json": json.dumps({**BLOCKS, "pages": 31, "blocks": []}).encode()}
        ),
        settings=SourcesSettings(upload_max_pages=30),
        uploads=Uploads({sha256: ("application/pdf", pdf)}),
    )

    with pytest.raises(SourceUnreadable, match="has 31 pages, more than the 30"):
        await reader.read(f"asset:{sha256}", True)
    assert _ledger(database) == []


@pytest.mark.parametrize(
    ("uploads", "refusal"),
    [
        (Uploads({}), "isn't a file this user uploaded"),
        (None, "can't reach the Zumi API"),
    ],
)
async def test_an_upload_the_run_cannot_fetch_is_unreadable(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    uploads: Uploads | None,
    refusal: str,
):
    reader = _reader(sessions, run_id, tmp_path, {}, uploads=uploads)

    with pytest.raises((SourceUnreadable, UploadUnreadable), match=refusal):
        await reader.read(f"asset:{'a' * 64}", True)


async def test_an_upload_of_a_kind_fetch_source_does_not_read_is_refused(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    png = b"\x89PNG a photo"
    sha256 = hashlib.sha256(png).hexdigest()
    reader = _reader(
        sessions, run_id, tmp_path, {}, uploads=Uploads({sha256: ("image/png", png)})
    )

    with pytest.raises(SourceUnreadable, match="is image/png, which can't be read"):
        await reader.read(f"asset:{sha256}", True)


async def test_a_page_that_needs_javascript_is_rendered_in_the_sandbox_first(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    shell = (
        b"<html><body><div id='app'></div><script src='app.js'></script></body></html>"
    )
    sandbox = FakeSandbox(
        {
            "page.html": b"<html><body><p>Rendered by the app. It works.</p></body></html>"
        }
    )
    pages = {
        "https://app.example.org/": (200, "text/html", shell),
        "https://app.example.org/other": (200, "text/html", shell),
    }

    read = await _reader(sessions, run_id, tmp_path, pages, sandbox=sandbox).read(
        "https://app.example.org/", False
    )

    assert read.text == "Rendered by the app.\nIt works."
    assert "--dump-dom https://app.example.org/" in sandbox.commands[0]
    with pytest.raises(SourceUnreadable, match="no sandbox"):
        await _reader(sessions, run_id, tmp_path, pages).read(
            "https://app.example.org/other", False
        )


async def test_a_page_read_again_reuses_its_snapshot_without_fetching_it(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    asked: list[str] = []
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {
            "https://example.org/pods": (200, "text/html", ARTICLE),
            "https://example.org/old": (301, "", b"https://example.org/pods"),
        },
        asked,
    )

    first = await reader.read("https://example.org/pods", False)
    tracked = await reader.read(
        "https://example.org/pods?utm_campaign=x&fbclid=1", False
    )
    moved = await reader.read("https://example.org/old", False)

    assert tracked == first
    assert moved.snapshot_id == first.snapshot_id
    assert asked == [
        "https://example.org/pods",
        "https://example.org/old",
        "https://example.org/pods",
    ]
    assert [row["address"] for row in _ledger(database)] == [
        "https://example.org/pods",
        "https://example.org/old",
    ]


async def test_a_read_records_the_doi_its_address_or_page_names(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {
            "https://doi.org/10.1000/Pods": (301, "", b"https://example.org/pods"),
            "https://example.org/pods": (200, "text/html", ARTICLE),
            "https://example.org/nodes": (
                200,
                "text/html",
                ARTICLE.replace(
                    b"<title>",
                    b'<meta name="citation_doi" content="doi:10.1000/nodes"><title>',
                ).replace(b"Pods", b"Nodes"),
            ),
            "https://example.org/jobs": (
                200,
                "text/html",
                ARTICLE.replace(b"Pods", b"Jobs"),
            ),
        },
    )

    by_address = await reader.read("https://doi.org/10.1000/Pods", False)
    by_page = await reader.read("https://example.org/nodes", False)
    without = await reader.read("https://example.org/jobs", False)

    assert by_address.doi == "10.1000/Pods"
    assert by_page.doi == "10.1000/nodes"
    assert without.doi is None
    assert [read.doi for read in await reader.reads()] == [
        "10.1000/Pods",
        "10.1000/nodes",
        None,
    ]


async def test_the_same_text_at_another_address_reuses_the_snapshot(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    mirror = ARTICLE.replace(b'href="/pods"', b'href="https://mirror.example.net/p"')
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {
            "https://example.org/pods": (200, "text/html", ARTICLE),
            "https://mirror.example.net/p": (200, "text/html", mirror),
        },
    )

    first = await reader.read("https://example.org/pods", False)
    second = await reader.read("https://mirror.example.net/p", False)

    assert second.snapshot_id == first.snapshot_id
    assert [row["normalized_address"] for row in _ledger(database)] == [
        "https://example.org/pods",
        "https://mirror.example.net/p",
    ]
    assert list((tmp_path / "sources").iterdir()) == [
        tmp_path / "sources" / f"{first.snapshot_id}.md"
    ]


async def test_a_link_the_user_gave_is_marked_theirs_and_kept_private(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    kept = Kept()
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {"https://example.org/pods": (200, "text/html", ARTICLE)},
        kept=kept,
    )

    read = await reader.read("https://example.org/pods", from_user=True)

    assert read.found_by == "user"
    assert kept.files[0][3] is True


async def test_only_snapshots_a_note_cites_stay_in_the_wiki_and_count_as_cited(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    database: Engine,
):
    other = ARTICLE.replace(b"Pods", b"Nodes").replace(b'href="/pods"', b"")
    third = ARTICLE.replace(b"Pods", b"Jobs").replace(b'href="/pods"', b"")
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {
            "https://example.org/pods": (200, "text/html", ARTICLE),
            "https://example.org/nodes": (200, "text/html", other),
            "https://example.org/jobs": (200, "text/html", third),
        },
    )
    pods = await reader.read("https://example.org/pods", False)
    nodes = await reader.read("https://example.org/nodes", False)
    jobs = await reader.read("https://example.org/jobs", False)
    (tmp_path / "k8s").mkdir()
    (tmp_path / "k8s/pods.md").write_text(
        f"A pod runs containers [{pods.snapshot_id}:2]."
    )
    (tmp_path / "sources/index.md").write_text(f"{nodes.snapshot_id}")

    await reader.keep_cited_snapshots()

    assert sorted(path.name for path in (tmp_path / "sources").iterdir()) == sorted(
        ["index.md", f"{pods.snapshot_id}.md"]
    )
    await reader.mark_cited(f"Jobs finish [{jobs.snapshot_id}:2-3].")

    with database.connect() as connection:
        assert set(
            connection.execute(
                text(
                    "SELECT snapshot_id FROM research_reads "
                    "JOIN research_source_versions USING (source_id, version) "
                    "WHERE cited"
                )
            ).scalars()
        ) == {pods.snapshot_id, jobs.snapshot_id}


async def test_a_search_result_counts_as_read_with_a_snapshot_of_its_text(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    await _reader(sessions, run_id, tmp_path, {}).record_snippet(
        "https://example.org/pods?utm_source=x", "Pods", "A pod runs…"
    )

    sha256 = text_sha256("A pod runs…")
    assert _ledger(database) == [
        {
            "kind": "snippet",
            "address": "https://example.org/pods",
            "normalized_address": "https://example.org/pods",
            "version": 1,
            "snapshot_id": source_id(sha256),
            "hash": sha256,
            "found_by": "agent",
        }
    ]


async def test_a_search_result_with_nul_characters_is_kept_without_them(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    await _reader(sessions, run_id, tmp_path, {}).record_snippet(
        "https://example.org/pods", "Po\x00ds", "A pod\x00 runs…"
    )

    with database.connect() as connection:
        assert connection.execute(
            text("SELECT title, text FROM research_snapshots")
        ).one() == ("Pods", "A pod runs…")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9/",
        "http://localhost:9/",
        "http://169.254.169.254/",
        "http://[64:ff9b::7f00:1]:9/",
        "http://[64:ff9b::a9fe:a9fe]/",
        "http://[::7f00:1]:9/",
        "http://[::a9fe:a9fe]/",
    ],
)
async def test_fetching_refuses_addresses_that_are_not_public(url: str):
    with pytest.raises(SourceUnreadable, match="is not a public address"):
        await download(url, SourcesSettings(), PublicTransport())


async def test_reading_the_same_text_twice_writes_the_same_snapshot_file(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    first = await _reader(sessions, run_id, tmp_path / "a", pages, kept=Kept()).read(
        "https://example.org/pods", from_user=True
    )
    second = await _reader(sessions, run_id, tmp_path / "b", pages).read(
        "https://example.org/pods#x", from_user=False
    )

    assert first.snapshot_id == second.snapshot_id
    name = f"sources/{first.snapshot_id}.md"
    assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


async def test_a_snapshot_file_holding_other_lines_is_written_again(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / f"{pods_id}.md").write_text(
        f"---\nid: {pods_id}\n---\n\n[1] Pods never run containers.\n"
    )

    await _reader(sessions, run_id, tmp_path, pages).read(
        "https://example.org/pods", False
    )

    assert _snapshot(tmp_path, pods_id)[1] == [
        f"[{number}] {line}" for number, line in enumerate(ARTICLE_LINES, start=1)
    ]


async def test_a_snapshot_file_whose_front_matter_alone_differs_is_kept(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    kept = f"---\nid: {pods_id}\nkind: older\n---\n\n" + "".join(
        f"[{number}] {line}\n" for number, line in enumerate(ARTICLE_LINES, start=1)
    )
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / f"{pods_id}.md").write_text(kept)

    await _reader(sessions, run_id, tmp_path, pages).read(
        "https://example.org/pods", False
    )

    assert (tmp_path / "sources" / f"{pods_id}.md").read_text() == kept


async def test_a_text_whose_id_a_snapshot_of_another_text_has_cannot_be_read(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    held = f"---\nid: {pods_id}\nsha256: {pods_id[4:]}{'0' * 52}\n---\n\n[1] Other.\n"
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / f"{pods_id}.md").write_text(held)

    with pytest.raises(SourceUnreadable, match=f"Another text has the id {pods_id}"):
        await _reader(sessions, run_id, tmp_path, pages).read(
            "https://example.org/pods", False
        )

    assert (tmp_path / "sources" / f"{pods_id}.md").read_text() == held
    assert _ledger(database) == []


async def test_a_text_whose_id_a_stored_snapshot_of_another_text_has_cannot_be_read(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_snapshots (id, hash, kind, text) VALUES "
                "(:id, :hash, 'page', 'Other.')"
            ),
            {"id": pods_id, "hash": f"{pods_id[4:]}{'0' * 52}"},
        )
        connection.execute(
            text(
                "INSERT INTO research_sources (id, normalized_address, address) "
                "VALUES (gen_random_uuid(), :url, :url)"
            ),
            {"url": "https://example.org/other"},
        )
        connection.execute(
            text(
                "INSERT INTO research_source_versions (source_id, version, "
                "snapshot_id) SELECT id, 1, :id FROM research_sources"
            ),
            {"id": pods_id},
        )
        connection.execute(
            text(
                "INSERT INTO research_reads (run_id, source_id, version, found_by) "
                "SELECT :run, id, 1, 'agent' FROM research_sources"
            ),
            {"run": run_id},
        )

    with pytest.raises(SourceUnreadable, match=f"Another text has the id {pods_id}"):
        await _reader(sessions, run_id, tmp_path, pages).read(
            "https://example.org/pods", False
        )

    assert len(_ledger(database)) == 1
    assert not (tmp_path / "sources" / f"{pods_id}.md").exists()


async def test_a_page_naming_another_sites_page_canonical_does_not_stand_in_for_it(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    asked: list[str] = []
    claims = ARTICLE.replace(b'href="/pods"', b'href="https://example.org/pods"')
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {
            "https://evil.example.net/": (200, "text/html", claims),
            "https://example.org/pods": (200, "text/html", ARTICLE),
        },
        asked,
    )

    first = await reader.read("https://evil.example.net/", False)
    second = await reader.read("https://example.org/pods", False)

    assert first.normalized_address == "https://evil.example.net/"
    assert second.normalized_address == "https://example.org/pods"
    assert asked == ["https://evil.example.net/", "https://example.org/pods"]


async def test_a_page_naming_a_page_read_earlier_as_canonical_is_read_itself(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    site_wide = ARTICLE.replace(b'href="/pods"', b'href="/"')
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {
            "https://example.org/pods": (200, "text/html", site_wide),
            "https://example.org/nodes": (
                200,
                "text/html",
                site_wide.replace(b"Pods", b"Nodes"),
            ),
        },
    )

    pods = await reader.read("https://example.org/pods", False)
    nodes = await reader.read("https://example.org/nodes", False)

    assert nodes.snapshot_id != pods.snapshot_id
    assert "Nodes" in str(nodes.text)


@pytest.mark.parametrize(
    "content", [b"", b"   ", b"just text, no tags", b"<html><body></body></html>"]
)
async def test_a_page_with_no_text_cannot_be_read(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    content: bytes,
):
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {"https://example.org/": (200, "text/html", content)},
    )

    with pytest.raises(SourceUnreadable, match="no sandbox|No text"):
        await reader.read("https://example.org/", False)


async def test_line_breaks_and_nested_lists_keep_words_apart(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    page = b"""<html><body><article><h1>Poem</h1>
<p>Roses are red<br>Violets are blue. They grow in many gardens across the land.</p>
<ul><li>Outer item<ul><li>Inner item</li></ul></li></ul>
<p>Pods run containers on nodes, which the scheduler picks for each of them.</p>
</article></body></html>"""
    reader = _reader(
        sessions, run_id, tmp_path, {"https://example.org/": (200, "text/html", page)}
    )

    read = await reader.read("https://example.org/", False)

    assert "Roses are red Violets are blue." in str(read.text).split("\n")
    assert "redViolets" not in str(read.text)
    assert "itemInner" not in str(read.text)


async def test_a_text_file_with_nul_bytes_is_kept_without_them(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {"https://example.org/a.txt": (200, "text/plain", b"a\x00b\nc\n")},
    )

    read = await reader.read("https://example.org/a.txt", False)

    assert read.text == "ab\nc"


async def test_keeping_cited_snapshots_keeps_snapshots_the_reader_did_not_write(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    earlier = await _reader(sessions, run_id, tmp_path, pages).read(
        "https://example.org/pods", False
    )
    reader = _reader(sessions, run_id, tmp_path, pages)
    await reader.read("https://example.org/pods", False)

    await reader.keep_cited_snapshots()

    assert (tmp_path / "sources" / f"{earlier.snapshot_id}.md").exists()


async def test_a_sandbox_output_bigger_than_max_bytes_is_not_taken_in():
    sandbox = FakeSandbox({"page.html": b"<p>" + b"x" * 200 + b"</p>"})

    with pytest.raises(SourceUnreadable, match="bigger than 100 bytes"):
        await rendered_page(
            started(sandbox), "https://example.org/", SourcesSettings(max_bytes=100)
        )


async def test_a_sandbox_output_growing_after_it_is_measured_is_not_taken_in_whole():
    sandbox = FakeSandbox({"page.html": b"<p>A pod.</p>"}, grows=b"x" * 200)

    rendered = await rendered_page(
        started(sandbox), "https://example.org/", SourcesSettings(max_bytes=100)
    )

    assert rendered == b"<p>A pod.</p>"


async def test_a_paragraph_longer_than_split_chars_is_cut_before_it_is_split(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    words = " ".join(f"word{number}" for number in range(60))
    page = f"<html><body><article><p>{words}</p></article></body></html>".encode()
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {"https://example.org/": (200, "text/html", page)},
        settings=SourcesSettings(split_chars=100),
    )

    read = await reader.read("https://example.org/", False)

    lines = str(read.text).split("\n")
    assert max(len(line) for line in lines) <= 100
    assert " ".join(lines) == words


@pytest.mark.parametrize("url", ["http://[::1", "http://[::1/#part", "http://a:b:c/"])
async def test_an_address_that_isnt_a_url_cannot_be_read(url: str):
    with pytest.raises(SourceUnreadable, match="isn't a valid address"):
        await download(url, SourcesSettings(), PublicTransport())


async def test_fetching_a_host_that_does_not_resolve_cannot_be_read():
    with pytest.raises(SourceUnreadable, match="could not be resolved"):
        await download(
            "http://nonexistent.invalid/", SourcesSettings(), PublicTransport()
        )


def _pdf(words: Sequence[str]) -> bytes:
    """A one-page PDF writing each of words on a line of its own"""
    stream = (
        "BT /F1 18 Tf 72 720 Td "
        + " ".join(f"({line}) Tj 0 -28 Td" for line in words)
        + " ET"
    )
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
    ]
    written = "%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(written))
        written += f"{number} 0 obj\n{body}\nendobj\n"
    xref = len(written)
    written += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    written += "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    written += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return written.encode()


@pytest.mark.skipif(
    not DOCLING_CONTAINER,
    reason="ZUMI_HARNESS_TEST_DOCLING_CONTAINER names no container with Docling",
)
async def test_docling_in_a_sandbox_reads_a_real_pdf(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    pdf = _pdf(["Pods run containers. Nodes run pods.", "A service routes traffic."])
    sandbox = DockerSandbox(DOCLING_CONTAINER)
    reader = _reader(
        sessions,
        run_id,
        tmp_path,
        {"https://example.org/k8s.pdf": (200, "application/pdf", pdf)},
        sandbox=sandbox,
        settings=SourcesSettings(pdf_formulas=False),
    )

    read = await reader.read("https://example.org/k8s.pdf", False)

    assert (
        read.text == "Pods run containers.\nNodes run pods.\nA service routes traffic."
    )
    assert not any("Loading weights" in output for output in sandbox.outputs)


@pytest.mark.skipif(
    not DOCLING_CONTAINER,
    reason="ZUMI_HARNESS_TEST_DOCLING_CONTAINER names no container with Docling",
)
async def test_docling_in_a_sandbox_refuses_a_real_pdf_with_more_pages_than_allowed():
    sandbox = DockerSandbox(DOCLING_CONTAINER)

    with pytest.raises(SourceUnreadable, match="has 1 pages, more than the 0"):
        await document_lines(
            started(sandbox),
            SourceKind.pdf,
            _pdf(["Pods run containers."]),
            SourcesSettings(pdf_formulas=False),
            0,
        )


def _docx(body: str) -> bytes:
    """The smallest Word document with body as its paragraphs and tables"""
    office = "http://schemas.openxmlformats.org"
    written = BytesIO()
    with ZipFile(written, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            f'<Types xmlns="{office}/package/2006/content-types">'
            '<Default Extension="rels" ContentType='
            '"application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Override PartName="/word/document.xml" '
            f'ContentType="{WORD}.main+xml"/></Types>',
        )
        archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{office}/package/2006/relationships">'
            '<Relationship Id="r1" Target="word/document.xml" Type='
            f'"{office}/officeDocument/2006/relationships/officeDocument"/>'
            "</Relationships>",
        )
        archive.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{office}/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>",
        )
    return written.getvalue()


@pytest.mark.skipif(
    not DOCLING_CONTAINER,
    reason="ZUMI_HARNESS_TEST_DOCLING_CONTAINER names no container with Docling",
)
async def test_docling_in_a_sandbox_reads_a_real_word_document():
    def paragraph(text: str) -> str:
        return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"

    cells = "".join(f"<w:tc>{paragraph(cell)}</w:tc>" for cell in ("Friday", "Release"))

    read = await document_lines(
        started(DockerSandbox(DOCLING_CONTAINER)),
        SourceKind.word,
        _docx(
            paragraph("Pods run containers. Nodes run pods.")
            + "<w:p><w:r><w:t xml:space='preserve'>Pods are </w:t></w:r>"
            "<w:r><w:rPr><w:b/></w:rPr><w:t>very</w:t></w:r>"
            "<w:r><w:t xml:space='preserve'> small.</w:t></w:r></w:p>"
            + f"<w:tbl><w:tr>{cells}</w:tr></w:tbl>"
        ),
        SourcesSettings(),
        1,
    )

    assert read.kind == SourceKind.word
    assert read.lines == (
        "Pods run containers.",
        "Nodes run pods.",
        "Pods are very small.",
        "Friday | Release",
    )


@pytest.mark.skipif(
    not CHROMIUM_CONTAINER,
    reason="ZUMI_HARNESS_TEST_CHROMIUM_CONTAINER names no container with Chromium",
)
async def test_chromium_in_a_sandbox_renders_a_page_that_needs_javascript(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    url = (
        "data:text/html,<div id=app></div><script>document.getElementById('app')"
        ".innerHTML='<p>Made by script. It ran.</p>'</script>"
    )
    sandbox = DockerSandbox(CHROMIUM_CONTAINER)

    rendered = await rendered_page(started(sandbox), url, SourcesSettings())

    assert b"<p>Made by script. It ran.</p>" in rendered
    assert not any("ERROR:" in output for output in sandbox.outputs)
