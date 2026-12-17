import hashlib
import json
import os
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest
import yaml
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine
from youtube_transcript_api import FetchedTranscript, FetchedTranscriptSnippet

from src.clients.errors import UploadUnreadable
from src.core.config import SourcesSettings
from src.infrastructure.sources import (
    PublicTransport,
    SourceReader,
    SourceUnreadable,
)
from src.infrastructure.sources.fetch import download
from src.infrastructure.sources.lines import source_id, text_sha256
from src.infrastructure.sources.reader import WriteNote
from src.infrastructure.sources.sandboxed import pdf_lines, rendered_page
from tests.conftest import DATABASE_URL
from tests.infrastructure.sources.conftest import DockerSandbox, FakeSandbox, started

DOCLING_CONTAINER = os.environ.get("ZUMI_HARNESS_TEST_DOCLING_CONTAINER", "")
"""A running container with Docling, standing in for the extraction sandbox"""

CHROMIUM_CONTAINER = os.environ.get("ZUMI_HARNESS_TEST_CHROMIUM_CONTAINER", "")
"""A running container with chromium-headless-shell, standing in for the
extraction sandbox"""

SCOPE = "scope-1"
"""The research call the tests' reads belong to"""

OTHER_SCOPE = "scope-2"
"""Another research call"""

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

BLOCKS = {
    "extractor": "docling 2.158.0",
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
    engine: AsyncEngine,
    run_id: str,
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
        engine,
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
                    "SELECT tool_call_id, kind, url, final_url, canonical_url, status, "
                    "source_id, sha256, from_user, raw_url, text IS NOT NULL AS kept "
                    "FROM source_reads ORDER BY id"
                )
            )
        ]


def _snapshot(wiki: Path, source_id: str) -> tuple[dict[str, object], list[str]]:
    _, front, body = (
        (wiki / "sources" / f"{source_id}.md").read_text().split("---\n", 2)
    )
    return yaml.safe_load(front), body.strip("\n").split("\n")


async def test_a_page_becomes_a_snapshot_whose_numbered_lines_name_its_sentences(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    kept = Kept()
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {"https://example.org/pods?utm_source=feed": (200, "text/html", ARTICLE)},
        kept=kept,
    )

    read = await reader.read(
        "https://example.org/pods?utm_source=feed#top", SCOPE, "call-1", from_user=False
    )

    sha256 = hashlib.sha256("\n".join(ARTICLE_LINES).encode()).hexdigest()
    assert read.source_id == f"src_{sha256[:12]}"
    assert read.text == "\n".join(ARTICLE_LINES)
    front, body = _snapshot(tmp_path, read.source_id)
    assert body == [f"[{n}] {line}" for n, line in enumerate(ARTICLE_LINES, start=1)]
    assert front == {
        "id": read.source_id,
        "sha256": sha256,
        "kind": "page",
        "extractor": read.extractor,
        "machine_read": [],
    }
    assert read.title == "Pods"
    assert str(read.extractor).startswith("trafilatura ")
    assert kept.files == [
        (hashlib.sha256(ARTICLE).hexdigest(), "text/html", ARTICLE, False)
    ]
    assert _ledger(database) == [
        {
            "tool_call_id": "call-1",
            "kind": "page",
            "url": "https://example.org/pods?utm_source=feed#top",
            "final_url": "https://example.org/pods?utm_source=feed",
            "canonical_url": "https://example.org/pods",
            "status": 200,
            "source_id": read.source_id,
            "sha256": sha256,
            "from_user": False,
            "raw_url": "https://zumi.test/api/sources/"
            + hashlib.sha256(ARTICLE).hexdigest(),
            "kept": True,
        }
    ]


async def test_the_same_text_always_gets_the_same_id_and_lines(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    first = await _reader(engine, run_id, tmp_path / "a", pages).read(
        "https://example.org/pods", SCOPE, "call-1", from_user=False
    )
    again = await _reader(engine, run_id, tmp_path / "b", pages).read(
        "https://example.org/pods", OTHER_SCOPE, "call-2", from_user=False
    )

    assert (first.source_id, first.text) == (again.source_id, again.text)


async def test_a_github_file_becomes_a_snapshot_numbered_by_its_lines(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    reader = _reader(
        engine,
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

    read = await reader.read(
        "https://github.com/acme/tool/blob/main/src/run.py", SCOPE, "call-1", False
    )

    assert read.kind == "code"
    assert read.canonical_url == "https://github.com/acme/tool/blob/main/src/run.py"
    assert _snapshot(tmp_path, str(read.source_id))[1] == [
        "[1] import os",
        "[2] ",
        "[3] ",
        "[4] def main():",
        "[5]     return os.sep",
    ]


async def test_a_youtube_video_becomes_a_snapshot_of_its_timed_captions(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    kept = Kept()
    reader = _reader(engine, run_id, tmp_path, {}, kept=kept)

    read = await reader.read("https://youtu.be/dQw4w9WgXcQ?t=5", SCOPE, "call-1", False)

    assert read.kind == "transcript"
    assert read.canonical_url == "https://youtu.be/dQw4w9WgXcQ?t=5"
    assert _snapshot(tmp_path, str(read.source_id))[1] == [
        "[1] [0:00] Hello and welcome.",
        "[2] [1:02:05] Pods run containers.",
    ]
    assert json.loads(kept.files[0][2])[2] == {
        "text": "Pods run\ncontainers.",
        "start": 3725.4,
        "duration": 2,
    }


async def test_a_pdf_becomes_a_snapshot_read_by_docling_in_the_sandbox(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    sandbox = FakeSandbox({"blocks.json": json.dumps(BLOCKS).encode()})
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {"https://example.org/paper.pdf": (200, "application/pdf", b"%PDF-1.4 paper")},
        sandbox=sandbox,
    )

    read = await reader.read("https://example.org/paper.pdf", SCOPE, "call-1", False)

    front, body = _snapshot(tmp_path, str(read.source_id))
    assert body == [
        "[1] Attention is all you need.",
        "[2] It says so.",
        "[3] $$\\mathrm{softmax}(QK^T)V$$",
        "[4] Model | BLEU",
        "[5] Big | 28.4",
    ]
    assert front["kind"] == "pdf"
    assert front["machine_read"] == [3]
    assert str(front["extractor"]).startswith("docling 2.158.0, pysbd ")
    assert str(front["extractor"]).endswith(", split_chars 10000")
    assert b"%PDF-1.4 paper" in sandbox.uploaded.values()
    assert "blocks.json formulas" in sandbox.commands[0]


async def test_a_pdf_the_user_uploaded_becomes_a_snapshot_marked_theirs(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    pdf = b"%PDF-1.4 slides"
    sha256 = hashlib.sha256(pdf).hexdigest()
    sandbox = FakeSandbox({"blocks.json": json.dumps(BLOCKS).encode()})
    uploads = Uploads({sha256: ("application/pdf", pdf)})
    kept = Kept()
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {},
        sandbox=sandbox,
        kept=kept,
        settings=SourcesSettings(upload_max_bytes=1000, upload_max_pages=30),
        uploads=uploads,
    )

    read = await reader.read(f"asset:{sha256}", SCOPE, "call-1", True)

    assert str(read.text).split("\n")[:2] == [
        "Attention is all you need.",
        "It says so.",
    ]
    assert _snapshot(tmp_path, str(read.source_id))[0]["kind"] == "pdf"
    assert uploads.asked == [(sha256, 1000)]
    assert pdf in sandbox.uploaded.values()
    assert sandbox.commands[0].endswith("blocks.json formulas 30) > /dev/null 2>&1")
    assert not kept.files
    assert _ledger(database) == [
        {
            "tool_call_id": "call-1",
            "kind": "pdf",
            "url": f"asset:{sha256}",
            "final_url": None,
            "canonical_url": f"asset:{sha256}",
            "status": None,
            "source_id": read.source_id,
            "sha256": read.sha256,
            "from_user": True,
            "raw_url": None,
            "kept": True,
        }
    ]


@pytest.mark.parametrize(
    ("media_type", "content", "lines"),
    [
        ("text/html", ARTICLE, ARTICLE_LINES),
        ("text/x-python", CODE.encode(), CODE.rstrip("\n").split("\n")),
    ],
)
async def test_an_uploaded_page_or_text_file_is_read_by_its_kind(
    engine: AsyncEngine,
    run_id: str,
    tmp_path: Path,
    media_type: str,
    content: bytes,
    lines: list[str],
):
    sha256 = hashlib.sha256(content).hexdigest()
    reader = _reader(
        engine, run_id, tmp_path, {}, uploads=Uploads({sha256: (media_type, content)})
    )

    read = await reader.read(f"asset:{sha256}", SCOPE, "call-1", True)

    assert str(read.text).split("\n") == lines


async def test_an_upload_with_more_pages_than_an_upload_may_have_is_refused(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    pdf = b"%PDF-1.4 a long book"
    sha256 = hashlib.sha256(pdf).hexdigest()
    reader = _reader(
        engine,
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
        await reader.read(f"asset:{sha256}", SCOPE, "call-1", True)
    assert _ledger(database) == []


@pytest.mark.parametrize(
    ("uploads", "refusal"),
    [
        (Uploads({}), "isn't a file this user uploaded"),
        (None, "can't reach the Zumi API"),
    ],
)
async def test_an_upload_the_run_cannot_fetch_is_unreadable(
    engine: AsyncEngine,
    run_id: str,
    tmp_path: Path,
    uploads: Uploads | None,
    refusal: str,
):
    reader = _reader(engine, run_id, tmp_path, {}, uploads=uploads)

    with pytest.raises((SourceUnreadable, UploadUnreadable), match=refusal):
        await reader.read(f"asset:{'a' * 64}", SCOPE, "call-1", True)


async def test_an_upload_of_a_kind_fetch_source_does_not_read_is_refused(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    png = b"\x89PNG a photo"
    sha256 = hashlib.sha256(png).hexdigest()
    reader = _reader(
        engine, run_id, tmp_path, {}, uploads=Uploads({sha256: ("image/png", png)})
    )

    with pytest.raises(SourceUnreadable, match="is image/png, which can't be read"):
        await reader.read(f"asset:{sha256}", SCOPE, "call-1", True)


async def test_a_page_that_needs_javascript_is_rendered_in_the_sandbox_first(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    shell = (
        b"<html><body><div id='app'></div><script src='app.js'></script></body></html>"
    )
    sandbox = FakeSandbox(
        {
            "page.html": b"<html><body><p>Rendered by the app. It works.</p></body></html>"
        }
    )
    pages = {"https://app.example.org/": (200, "text/html", shell)}

    read = await _reader(engine, run_id, tmp_path, pages, sandbox=sandbox).read(
        "https://app.example.org/", SCOPE, "call-1", False
    )

    assert read.text == "Rendered by the app.\nIt works."
    assert "--dump-dom https://app.example.org/" in sandbox.commands[0]
    with pytest.raises(SourceUnreadable, match="no sandbox"):
        await _reader(engine, run_id, tmp_path, pages).read(
            "https://app.example.org/", OTHER_SCOPE, "call-2", False
        )


async def test_a_page_read_again_reuses_its_snapshot_without_fetching_it(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    asked: list[str] = []
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {
            "https://example.org/pods": (200, "text/html", ARTICLE),
            "https://example.org/old": (301, "", b"https://example.org/pods"),
        },
        asked,
    )

    first = await reader.read("https://example.org/pods", SCOPE, "call-1", False)
    tracked = await reader.read(
        "https://example.org/pods?utm_campaign=x&fbclid=1", SCOPE, "call-2", False
    )
    moved = await reader.read("https://example.org/old", SCOPE, "call-3", False)

    assert tracked == first
    assert moved.source_id == first.source_id
    assert asked == [
        "https://example.org/pods",
        "https://example.org/old",
        "https://example.org/pods",
    ]
    assert [row["tool_call_id"] for row in _ledger(database)] == ["call-1", "call-3"]


async def test_a_read_records_the_doi_its_address_or_page_names(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    reader = _reader(
        engine,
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
        },
    )

    by_address = await reader.read("https://doi.org/10.1000/Pods", SCOPE, "c-1", False)
    by_page = await reader.read("https://example.org/nodes", SCOPE, "c-2", False)
    without = await reader.read("https://example.org/pods", OTHER_SCOPE, "c-3", False)

    assert by_address.doi == "10.1000/Pods"
    assert by_page.doi == "10.1000/nodes"
    assert without.doi is None
    assert [read.doi for read in await reader.reads(SCOPE)] == [
        "10.1000/Pods",
        "10.1000/nodes",
    ]


async def test_the_same_text_at_another_address_reuses_the_snapshot(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    mirror = ARTICLE.replace(b'href="/pods"', b'href="https://mirror.example.net/p"')
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {
            "https://example.org/pods": (200, "text/html", ARTICLE),
            "https://mirror.example.net/p": (200, "text/html", mirror),
        },
    )

    first = await reader.read("https://example.org/pods", SCOPE, "call-1", False)
    second = await reader.read("https://mirror.example.net/p", SCOPE, "call-2", False)

    assert second.source_id == first.source_id
    assert [row["canonical_url"] for row in _ledger(database)] == [
        "https://example.org/pods",
        "https://mirror.example.net/p",
    ]
    assert list((tmp_path / "sources").iterdir()) == [
        tmp_path / "sources" / f"{first.source_id}.md"
    ]


async def test_a_link_the_user_gave_is_marked_theirs_and_kept_private(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    kept = Kept()
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {"https://example.org/pods": (200, "text/html", ARTICLE)},
        kept=kept,
    )

    read = await reader.read(
        "https://example.org/pods", SCOPE, "call-1", from_user=True
    )

    assert read.from_user
    assert kept.files[0][3] is True


async def test_only_snapshots_a_note_cites_stay_in_the_wiki_and_the_answers_in_the_ledger(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    other = ARTICLE.replace(b"Pods", b"Nodes").replace(b'href="/pods"', b"")
    third = ARTICLE.replace(b"Pods", b"Jobs").replace(b'href="/pods"', b"")
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {
            "https://example.org/pods": (200, "text/html", ARTICLE),
            "https://example.org/nodes": (200, "text/html", other),
            "https://example.org/jobs": (200, "text/html", third),
        },
    )
    pods = await reader.read("https://example.org/pods", SCOPE, "call-1", False)
    nodes = await reader.read("https://example.org/nodes", SCOPE, "call-2", False)
    jobs = await reader.read("https://example.org/jobs", SCOPE, "call-3", False)
    (tmp_path / "k8s").mkdir()
    (tmp_path / "k8s/pods.md").write_text(
        f"A pod runs containers [{pods.source_id}:2]."
    )
    (tmp_path / "sources/index.md").write_text(f"{nodes.source_id}")

    await reader.keep_cited_snapshots(SCOPE)
    await reader.drop_uncited(SCOPE, f"Jobs finish [{jobs.source_id}:2-3].")

    assert sorted(path.name for path in (tmp_path / "sources").iterdir()) == sorted(
        ["index.md", f"{pods.source_id}.md"]
    )
    assert [(row["source_id"], row["kept"]) for row in _ledger(database)] == [
        (pods.source_id, True),
        (nodes.source_id, False),
        (jobs.source_id, True),
    ]


async def test_a_search_result_counts_as_read_but_partial_with_no_snapshot(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    await _reader(engine, run_id, tmp_path, {}).record_snippet(
        SCOPE, "call-1", "https://example.org/pods?utm_source=x", "Pods", "A pod runs…"
    )

    assert _ledger(database) == [
        {
            "tool_call_id": "call-1",
            "kind": "snippet",
            "url": "https://example.org/pods?utm_source=x",
            "final_url": None,
            "canonical_url": "https://example.org/pods",
            "status": None,
            "source_id": None,
            "sha256": None,
            "from_user": False,
            "raw_url": None,
            "kept": True,
        }
    ]


async def test_a_search_result_with_nul_characters_is_kept_without_them(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    await _reader(engine, run_id, tmp_path, {}).record_snippet(
        SCOPE, "call-1", "https://example.org/pods", "Po\x00ds", "A pod\x00 runs…"
    )

    with database.connect() as connection:
        assert connection.execute(
            text("SELECT title, text FROM source_reads")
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
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    first = await _reader(engine, run_id, tmp_path / "a", pages, kept=Kept()).read(
        "https://example.org/pods", SCOPE, "call-1", from_user=True
    )
    second = await _reader(engine, run_id, tmp_path / "b", pages).read(
        "https://example.org/pods#x", OTHER_SCOPE, "call-2", from_user=False
    )

    assert first.source_id == second.source_id
    name = f"sources/{first.source_id}.md"
    assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


async def test_a_snapshot_file_holding_other_lines_is_written_again(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / f"{pods_id}.md").write_text(
        f"---\nid: {pods_id}\n---\n\n[1] Pods never run containers.\n"
    )

    await _reader(engine, run_id, tmp_path, pages).read(
        "https://example.org/pods", SCOPE, "call-1", False
    )

    assert _snapshot(tmp_path, pods_id)[1] == [
        f"[{number}] {line}" for number, line in enumerate(ARTICLE_LINES, start=1)
    ]


async def test_a_snapshot_file_whose_front_matter_alone_differs_is_kept(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    kept = f"---\nid: {pods_id}\nextractor: older\n---\n\n" + "".join(
        f"[{number}] {line}\n" for number, line in enumerate(ARTICLE_LINES, start=1)
    )
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / f"{pods_id}.md").write_text(kept)

    await _reader(engine, run_id, tmp_path, pages).read(
        "https://example.org/pods", SCOPE, "call-1", False
    )

    assert (tmp_path / "sources" / f"{pods_id}.md").read_text() == kept


async def test_a_text_whose_id_a_snapshot_of_another_text_has_cannot_be_read(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    held = f"---\nid: {pods_id}\nsha256: {pods_id[4:]}{'0' * 52}\n---\n\n[1] Other.\n"
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / f"{pods_id}.md").write_text(held)

    with pytest.raises(SourceUnreadable, match=f"Another text has the id {pods_id}"):
        await _reader(engine, run_id, tmp_path, pages).read(
            "https://example.org/pods", SCOPE, "call-1", False
        )

    assert (tmp_path / "sources" / f"{pods_id}.md").read_text() == held
    assert _ledger(database) == []


async def test_a_text_whose_id_the_research_call_read_for_another_text_cannot_be_read(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO source_reads (run_id, scope_id, tool_call_id, kind, url, "
                "canonical_url, source_id, sha256, from_user, text) VALUES (:run, "
                ":scope, 'call-0', 'page', :url, :url, :id, :sha256, false, 'Other.')"
            ),
            {
                "run": run_id,
                "scope": SCOPE,
                "url": "https://example.org/other",
                "id": pods_id,
                "sha256": f"{pods_id[4:]}{'0' * 52}",
            },
        )

    with pytest.raises(SourceUnreadable, match=f"Another text has the id {pods_id}"):
        await _reader(engine, run_id, tmp_path, pages).read(
            "https://example.org/pods", SCOPE, "call-1", False
        )

    assert len(_ledger(database)) == 1
    assert not (tmp_path / "sources" / f"{pods_id}.md").exists()


async def test_a_page_naming_another_sites_page_canonical_does_not_stand_in_for_it(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    asked: list[str] = []
    claims = ARTICLE.replace(b'href="/pods"', b'href="https://example.org/pods"')
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {
            "https://evil.example.net/": (200, "text/html", claims),
            "https://example.org/pods": (200, "text/html", ARTICLE),
        },
        asked,
    )

    first = await reader.read("https://evil.example.net/", SCOPE, "call-1", False)
    second = await reader.read("https://example.org/pods", SCOPE, "call-2", False)

    assert first.canonical_url == "https://evil.example.net/"
    assert second.canonical_url == "https://example.org/pods"
    assert asked == ["https://evil.example.net/", "https://example.org/pods"]


async def test_a_page_naming_a_page_read_earlier_as_canonical_is_read_itself(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    site_wide = ARTICLE.replace(b'href="/pods"', b'href="/"')
    reader = _reader(
        engine,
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

    pods = await reader.read("https://example.org/pods", SCOPE, "call-1", False)
    nodes = await reader.read("https://example.org/nodes", SCOPE, "call-2", False)

    assert nodes.source_id != pods.source_id
    assert "Nodes" in str(nodes.text)


@pytest.mark.parametrize(
    "content", [b"", b"   ", b"just text, no tags", b"<html><body></body></html>"]
)
async def test_a_page_with_no_text_cannot_be_read(
    engine: AsyncEngine, run_id: str, tmp_path: Path, content: bytes
):
    reader = _reader(
        engine, run_id, tmp_path, {"https://example.org/": (200, "text/html", content)}
    )

    with pytest.raises(SourceUnreadable, match="no sandbox|No text"):
        await reader.read("https://example.org/", SCOPE, "call-1", False)


async def test_line_breaks_and_nested_lists_keep_words_apart(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    page = b"""<html><body><article><h1>Poem</h1>
<p>Roses are red<br>Violets are blue. They grow in many gardens across the land.</p>
<ul><li>Outer item<ul><li>Inner item</li></ul></li></ul>
<p>Pods run containers on nodes, which the scheduler picks for each of them.</p>
</article></body></html>"""
    reader = _reader(
        engine, run_id, tmp_path, {"https://example.org/": (200, "text/html", page)}
    )

    read = await reader.read("https://example.org/", SCOPE, "call-1", False)

    assert "Roses are red Violets are blue." in str(read.text).split("\n")
    assert "redViolets" not in str(read.text)
    assert "itemInner" not in str(read.text)


async def test_a_text_file_with_nul_bytes_is_kept_without_them(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {"https://example.org/a.txt": (200, "text/plain", b"a\x00b\nc\n")},
    )

    read = await reader.read("https://example.org/a.txt", SCOPE, "call-1", False)

    assert read.text == "ab\nc"


async def test_dropping_uncited_reads_keeps_snapshots_the_run_did_not_write(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    pages = {"https://example.org/pods": (200, "text/html", ARTICLE)}
    earlier = await _reader(engine, run_id, tmp_path, pages).read(
        "https://example.org/pods", OTHER_SCOPE, "call-1", False
    )
    reader = _reader(engine, run_id, tmp_path, pages)
    await reader.read("https://example.org/pods", SCOPE, "call-2", False)

    await reader.keep_cited_snapshots(SCOPE)
    await reader.drop_uncited(SCOPE, "No citations.")

    assert (tmp_path / "sources" / f"{earlier.source_id}.md").exists()
    assert [row["kept"] for row in _ledger(database)] == [True, False]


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
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    words = " ".join(f"word{number}" for number in range(60))
    page = f"<html><body><article><p>{words}</p></article></body></html>".encode()
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {"https://example.org/": (200, "text/html", page)},
        settings=SourcesSettings(split_chars=100),
    )

    read = await reader.read("https://example.org/", SCOPE, "call-1", False)

    lines = str(read.text).split("\n")
    assert max(len(line) for line in lines) <= 100
    assert " ".join(lines) == words
    assert str(read.extractor).endswith(", split_chars 100")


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
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    pdf = _pdf(["Pods run containers. Nodes run pods.", "A service routes traffic."])
    sandbox = DockerSandbox(DOCLING_CONTAINER)
    reader = _reader(
        engine,
        run_id,
        tmp_path,
        {"https://example.org/k8s.pdf": (200, "application/pdf", pdf)},
        sandbox=sandbox,
        settings=SourcesSettings(pdf_formulas=False),
    )

    read = await reader.read("https://example.org/k8s.pdf", SCOPE, "call-1", False)

    assert (
        read.text == "Pods run containers.\nNodes run pods.\nA service routes traffic."
    )
    assert str(read.extractor).startswith("docling 2.")
    assert not any("Loading weights" in output for output in sandbox.outputs)


@pytest.mark.skipif(
    not DOCLING_CONTAINER,
    reason="ZUMI_HARNESS_TEST_DOCLING_CONTAINER names no container with Docling",
)
async def test_docling_in_a_sandbox_refuses_a_real_pdf_with_more_pages_than_allowed():
    sandbox = DockerSandbox(DOCLING_CONTAINER)

    with pytest.raises(SourceUnreadable, match="has 1 pages, more than the 0"):
        await pdf_lines(
            started(sandbox),
            _pdf(["Pods run containers."]),
            SourcesSettings(pdf_formulas=False),
            0,
        )


@pytest.mark.skipif(
    not CHROMIUM_CONTAINER,
    reason="ZUMI_HARNESS_TEST_CHROMIUM_CONTAINER names no container with Chromium",
)
async def test_chromium_in_a_sandbox_renders_a_page_that_needs_javascript(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    url = (
        "data:text/html,<div id=app></div><script>document.getElementById('app')"
        ".innerHTML='<p>Made by script. It ran.</p>'</script>"
    )
    sandbox = DockerSandbox(CHROMIUM_CONTAINER)

    rendered = await rendered_page(started(sandbox), url, SourcesSettings())

    assert b"<p>Made by script. It ran.</p>" in rendered
    assert not any("ERROR:" in output for output in sandbox.outputs)
