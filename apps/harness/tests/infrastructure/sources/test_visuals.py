import asyncio
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from youtube_transcript_api import FetchedTranscript, FetchedTranscriptSnippet

from src.core.config import SourcesSettings
from src.infrastructure.sources import SourceReader, visuals_traced
from tests.conftest import DATABASE_URL

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

VIDEO = "aircAruvnKk"
"""The video the tests' captions are of"""

OEMBED = (Path(__file__).parent / "fixtures" / "youtube_oembed.json").read_bytes()
"""YouTube's oEmbed answer for VIDEO, as recorded"""

EMBED = "https://www.youtube-nocookie.com/embed/"

CAPTIONS = [
    "[0:00] A pod is the smallest unit.",
    "[0:04] It runs one or more containers.",
    "[0:09] They share a network.",
    "[0:15] Next, deployments.",
]


def _captions(video: str, languages: Sequence[str]) -> FetchedTranscript:
    return FetchedTranscript(
        snippets=[
            FetchedTranscriptSnippet(
                text=line.split("] ", 1)[1], start=start, duration=4
            )
            for line, start in zip(CAPTIONS, (0.0, 4.2, 9.8, 15.0), strict=True)
        ],
        video_id=video,
        language="English",
        language_code="en",
        is_generated=False,
    )


def _youtube(asked: list[str], status: int = 200) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(
            status,
            headers={"Content-Type": "application/json"},
            content=OEMBED if status == 200 else b"Unauthorized",
        )

    return httpx.MockTransport(answer)


async def _transcript(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, wiki: Path
) -> str:
    read = await SourceReader(
        sessions,
        run_id,
        SourcesSettings(),
        httpx.MockTransport(lambda request: httpx.Response(404)),
        _captions,
        None,
        None,
        None,
        wiki,
        None,
    ).read(f"https://www.youtube.com/watch?v={VIDEO}", False)
    return str(read.snapshot_id)


def _part(
    start: int, end: int | None, lines: Sequence[str], citation: str, video=VIDEO
) -> str:
    plays = f"{EMBED}{video}?start={start}" + ("" if end is None else f"&end={end}")
    quoted = "\n".join(f"> {line}" for line in lines)
    return (
        f'# Pods\n\n<iframe src="{plays}" allowfullscreen></iframe>\n\n'
        f"{quoted} {citation}\n"
    )


async def _check(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    page: str,
    transport: httpx.AsyncBaseTransport,
    before: str = "",
    settings: SourcesSettings | None = None,
) -> dict[str, list[str]]:
    (wiki / "pods.md").write_text(page)
    return await partial(
        visuals_traced, sessions, run_id, settings or SourcesSettings(), transport
    )(wiki, {"pods.md": before}, ())


async def test_a_video_part_playing_the_lines_it_quotes_passes(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    snapshot = await _transcript(sessions, run_id, tmp_path)
    asked: list[str] = []

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        _part(0, 9, CAPTIONS[:2], f"[{snapshot}:1-2]"),
        _youtube(asked),
    )

    assert failures == {}
    assert asked == [
        (
            "https://www.youtube.com/oembed?url=https%3A%2F%2Fwww.youtube.com%2Fwatch"
            f"%3Fv%3D{VIDEO}&format=json"
        )
    ]


async def test_a_video_part_is_read_as_a_browser_reads_its_html(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    snapshot = await _transcript(sessions, run_id, tmp_path)
    part = _part(0, 9, CAPTIONS[:2], f"[{snapshot}:1-2]")

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        part.replace("&end=", "&amp;end=").replace("<iframe src", "<IFRAME SRC"),
        _youtube([]),
    )

    assert failures == {}


@pytest.mark.parametrize(
    "attributes",
    [
        ' srcdoc="&lt;img src=https://example.org/pod.png&gt;"',
        ' style="background: url(https://example.org/pod.png)"',
        " title=Pods",
        ' allowfullscreen onload="this.src=1"',
    ],
)
async def test_a_video_part_with_another_attribute_fails(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    attributes: str,
):
    snapshot = await _transcript(sessions, run_id, tmp_path)
    part = _part(0, 9, CAPTIONS[:2], f"[{snapshot}:1-2]")

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        part.replace(" allowfullscreen>", f"{attributes}>"),
        _youtube([]),
    )

    assert len(failures["pods.md"]) == 1
    assert failures["pods.md"][0].startswith(
        "it has HTML that shows media and isn't a video part: <iframe src="
    )


async def test_a_video_part_may_quote_some_of_the_lines_it_plays(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    snapshot = await _transcript(sessions, run_id, tmp_path)

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        _part(0, 15, [CAPTIONS[0], CAPTIONS[2]], f"[{snapshot}:1-3]"),
        _youtube([]),
    )

    assert failures == {}


async def test_a_video_part_ending_on_the_last_caption_plays_to_the_end(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    snapshot = await _transcript(sessions, run_id, tmp_path)

    assert (
        await _check(
            sessions,
            run_id,
            tmp_path,
            _part(9, None, CAPTIONS[2:], f"[{snapshot}:3-4]"),
            _youtube([]),
        )
        == {}
    )
    assert await _check(
        sessions,
        run_id,
        tmp_path,
        _part(9, 20, CAPTIONS[2:], f"[{snapshot}:3-4]"),
        _youtube([]),
    ) == {
        "pods.md": [
            (
                f"its video part of {VIDEO} must play the lines it quotes: from start=9, "
                "line 3's time, with no end, since line 4 is the last"
            )
        ]
    }


async def test_a_video_part_quoting_a_line_not_in_the_transcript_fails(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    snapshot = await _transcript(sessions, run_id, tmp_path)
    asked: list[str] = []

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        _part(
            0,
            9,
            [CAPTIONS[0], "[0:04] It runs exactly one container."],
            f"[{snapshot}:1-2]",
        ),
        _youtube(asked),
    )

    assert failures == {
        "pods.md": [
            (
                f"its video part of {VIDEO} quotes lines that aren't lines of {snapshot} as "
                "written, in order, from line 1 to line 2"
            )
        ]
    }
    assert asked == []


async def test_a_video_part_whose_times_are_not_its_lines_times_fails(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    snapshot = await _transcript(sessions, run_id, tmp_path)

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        _part(2, 9, CAPTIONS[:2], f"[{snapshot}:1-2]"),
        _youtube([]),
    )

    assert failures == {
        "pods.md": [
            (
                f"its video part of {VIDEO} must play the lines it quotes: from start=0, "
                "line 1's time, to end=9, the time of line 3, the line after"
            )
        ]
    }


async def test_a_video_part_of_a_video_youtube_wont_embed_fails(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    snapshot = await _transcript(sessions, run_id, tmp_path)

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        _part(0, 9, CAPTIONS[:2], f"[{snapshot}:1-2]"),
        _youtube([], status=401),
    )

    assert failures["pods.md"][0].startswith(
        f"YouTube's oEmbed doesn't confirm that video {VIDEO} exists and may be "
        "embedded: https://www.youtube.com/oembed?"
    )
    assert failures["pods.md"][0].endswith(
        "answered HTTP 401. Show another video, or none"
    )


async def test_a_video_part_quoting_another_videos_captions_fails(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    snapshot = await _transcript(sessions, run_id, tmp_path)

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        _part(0, 9, CAPTIONS[:2], f"[{snapshot}:1-2]", video="dQw4w9WgXcQ"),
        _youtube([]),
    )

    assert failures == {
        "pods.md": [
            (
                f"its video part plays dQw4w9WgXcQ but quotes {snapshot}, the captions of "
                f"{VIDEO}"
            )
        ]
    }


@pytest.mark.parametrize(
    "page",
    [
        f'<iframe src="{EMBED}{VIDEO}?start=0&end=9"></iframe>\n\nPods run containers.\n',
        f'<iframe src="https://example.org/{VIDEO}?start=0&end=9"></iframe>\n',
        '<img src="https://example.org/pod.png">\n',
        "![A pod](https://upload.wikimedia.org/pod.gif)\n",
        "Pods <img src=https://example.org/pod.png> run.\n",
    ],
)
async def test_media_no_source_traces_fails(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path, page: str
):
    failures = await _check(sessions, run_id, tmp_path, page, _youtube([]))

    assert len(failures["pods.md"]) == 1


@pytest.mark.parametrize(
    "page",
    [
        "![A pod](media/pod.png)\n",
        "![[pod.png]]\n",
        "`<img src=https://example.org/pod.png>`\n",
        "```html\n<iframe src='https://example.org/'></iframe>\n```\n",
    ],
)
async def test_the_wikis_own_images_and_code_pass(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path, page: str
):
    assert await _check(sessions, run_id, tmp_path, page, _youtube([])) == {}


async def test_media_the_page_had_before_the_run_is_not_checked(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    asked: list[str] = []
    kept = "![A pod](https://upload.wikimedia.org/pod.gif)\n"

    failures = await _check(
        sessions, run_id, tmp_path, f"{kept}\nMore.\n", _youtube(asked), before=kept
    )

    assert failures == {}
    assert asked == []


async def test_a_page_adding_more_video_parts_than_allowed_fails_without_asking_youtube(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    snapshot = await _transcript(sessions, run_id, tmp_path)
    part = _part(0, 9, CAPTIONS[:2], f"[{snapshot}:1-2]")
    asked: list[str] = []

    failures = await _check(
        sessions,
        run_id,
        tmp_path,
        f"{part}\n{part.removeprefix('# Pods')}",
        _youtube(asked),
        settings=SourcesSettings(max_video_parts=1),
    )

    assert failures == {
        "pods.md": [
            (
                "it adds 2 video parts, more than the 1 a page may add. Keep the ones "
                "that explain the most"
            )
        ]
    }
    assert asked == []


async def test_pages_are_read_off_the_event_loop(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    read_text = Path.read_text
    read_on_the_loop: list[str] = []

    def reading(path: Path, *args, **kwargs) -> str:
        try:
            asyncio.get_running_loop()
            read_on_the_loop.append(path.name)
        except RuntimeError:
            pass
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", reading)

    assert await _check(sessions, run_id, tmp_path, "# Pods\n", _youtube([])) == {}
    assert read_on_the_loop == []
