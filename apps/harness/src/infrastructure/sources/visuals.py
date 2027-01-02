import asyncio
import re
from collections import Counter
from collections.abc import Collection, Mapping
from functools import cache
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import httpx
import lxml.html
from markdown_it import MarkdownIt
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import SourcesSettings
from src.features.sources.enums import SourceKind
from src.features.sources.repository import get_user_image, get_user_source
from src.infrastructure.sources.errors import SourceUnreadable
from src.infrastructure.sources.fetch import download
from src.infrastructure.sources.images import source_line
from src.infrastructure.sources.urls import youtube_video

_MEDIA = re.compile(r"<(?:iframe|img|video|audio|embed|object|source)\b", re.IGNORECASE)
"""An HTML tag that shows media"""

_FRAME_ATTRIBUTES = frozenset({"src", "allowfullscreen"})
"""The attributes a video part's iframe may have"""

_PLAYS = re.compile(r"(?P<video>[\w-]+)\?start=(?P<start>\d+)(?:&end=(?P<end>\d+))?")
"""What a video part's address names after the embed address: the video, and the
seconds it starts and ends at"""

_CITED = re.compile(
    r"\s*\[(?P<id>src_[0-9a-f]{12}):(?P<first>\d+)(?:-(?P<last>\d+))?\]$"
)
"""The citation that ends a video part's quote"""

_CAPTION = re.compile(r"^\[(?:(?P<hours>\d+):)?(?P<minutes>\d+):(?P<seconds>\d\d)\] ")
"""The time a caption line of a transcript snapshot starts with"""

_SHOWS_SAVED = re.compile(r"!\[[^\n]*\bimg_[0-9a-f]{12}\b")
"""A line that shows an image saved into the wiki"""

_SAVED = re.compile(r"!\[\[(?P<id>img_[0-9a-f]{12})\.[a-z]+(?:\|[^\]\n]*)?\]\]")
"""A saved image's embed, ![[img_7f3a9c2e81b4.gif]] or with a size after |"""

_LONGEST_SHOWN = 200
"""Most characters of the HTML a failure quotes"""


class MediaBlock(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    html: str
    """An HTML block that shows media, which must be a video part's iframe"""

    quote: str | None
    """The lines of the one paragraph quoted right after it, none without one"""


class WebMedia(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    shown: str
    """A markdown image's address with a scheme, or inline HTML that shows media"""


class SavedImage(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    line: str
    """A line of a paragraph that shows an image saved into the wiki"""

    under: str
    """The paragraph's next line, empty when it has none"""


def _form(settings: SourcesSettings) -> str:
    """How a video part is written"""
    return (
        f'Write a video part as <iframe src="{settings.embed_url}<video id>?start='
        '<seconds>&end=<seconds>"></iframe>, with no attribute but src and '
        "allowfullscreen, a blank line, then the transcript lines it "
        "plays as fetch_source showed them, each after >, the last ending with their "
        "citation, such as [src_7f3a9c2e81b4:12-15]"
    )


@cache
def _markdown() -> MarkdownIt:
    """A CommonMark parser with GitHub's tables"""
    return MarkdownIt("commonmark").enable("table")


def _visuals(text: str) -> list[MediaBlock | WebMedia | SavedImage]:
    """The media text shows: HTML blocks with the paragraph quoted after each, images
    from addresses with a scheme or inline HTML outside code, and lines of paragraphs
    showing saved images with the line under each"""
    tokens = _markdown().parse(text)
    found: list[MediaBlock | WebMedia | SavedImage] = []
    for at, token in enumerate(tokens):
        if token.type == "html_block" and _MEDIA.search(token.content):
            after = tokens[at + 1 : at + 6]
            found.append(
                MediaBlock(
                    html=token.content.strip(),
                    quote=after[2].content
                    if [following.type for following in after]
                    == [
                        "blockquote_open",
                        "paragraph_open",
                        "inline",
                        "paragraph_close",
                        "blockquote_close",
                    ]
                    else None,
                )
            )
        lines = token.content.split("\n") if token.type == "inline" else []
        found += [
            SavedImage(
                line=line.strip(),
                under=lines[number + 1].strip() if number + 1 < len(lines) else "",
            )
            for number, line in enumerate(lines)
            if _SHOWS_SAVED.search(line)
        ]
        for child in token.children or () if token.type == "inline" else ():
            source = str(child.attrs.get("src", ""))
            if child.type == "image" and (
                urlsplit(source).scheme or source.startswith("//")
            ):
                found.append(WebMedia(shown=source))
            elif child.type == "html_inline" and _MEDIA.search(child.content):
                found.append(WebMedia(shown=child.content))
    return found


def video_part_citations(text: str) -> list[str]:
    """The citation that ends each video part's quote in text, as written"""
    return [
        cited[0].strip()
        for block in _visuals(text)
        if isinstance(block, MediaBlock)
        and block.quote is not None
        and (cited := _CITED.search(block.quote)) is not None
    ]


def _seconds(line: str) -> int | None:
    """When the caption line starts, in whole seconds, none for a line without a
    time"""
    found = _CAPTION.match(line)
    if found is None:
        return None
    return (
        int(found["hours"] or 0) * 3600
        + int(found["minutes"]) * 60
        + int(found["seconds"])
    )


async def _video_part_fails(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    settings: SourcesSettings,
    transport: httpx.AsyncBaseTransport,
    block: MediaBlock,
) -> str | None:
    """Why block isn't a video part that plays the lines it quotes from a video's
    transcript the user read, of a video YouTube's oEmbed answers for, none when it
    is"""
    frames = lxml.html.fragments_fromstring(block.html)
    frame = frames[0] if len(frames) == 1 and not isinstance(frames[0], str) else None
    url = (
        frame.get("src")
        if frame is not None
        and frame.tag == "iframe"
        and set(frame.keys()) <= _FRAME_ATTRIBUTES
        and not (frame.text or "").strip()
        and not len(frame)
        and not frame.tail
        else None
    )
    plays = (
        None
        if url is None or not url.startswith(settings.embed_url)
        else _PLAYS.fullmatch(url.removeprefix(settings.embed_url))
    )
    if plays is None:
        return (
            "it has HTML that shows media and isn't a video part: "
            f"{block.html[:_LONGEST_SHOWN]}. {_form(settings)}"
        )
    video = plays["video"]
    cited = None if block.quote is None else _CITED.search(block.quote)
    if block.quote is None or cited is None:
        return (
            f"its video part of {video} isn't followed by the transcript lines it "
            f"plays. {_form(settings)}"
        )
    snapshot = cited["id"]
    read = await get_user_source(sessions, run_id, snapshot)
    if read is None or read.kind != SourceKind.transcript or read.text is None:
        return (
            f"its video part of {video} quotes {snapshot}, which isn't the captions of "
            "a video you read. Read the video with fetch_source and quote its snapshot"
        )
    if youtube_video(read.address) != video:
        return (
            f"its video part plays {video} but quotes {snapshot}, the captions of "
            f"{youtube_video(read.address)}"
        )
    lines = read.text.split("\n")
    first = int(cited["first"])
    last = int(cited["last"] or first)
    if not 1 <= first <= last <= len(lines):
        return (
            f"its video part of {video} cites lines {first}-{last} of {snapshot}, "
            f"which has {len(lines)} lines"
        )
    quoted = [line.rstrip() for line in block.quote[: cited.start()].split("\n")]
    window = iter(lines[first - 1 : last])
    if (
        quoted[0] != lines[first - 1]
        or quoted[-1] != lines[last - 1]
        or not all(line in window for line in quoted)
    ):
        return (
            f"its video part of {video} quotes lines that aren't lines of {snapshot} "
            f"as written, in order, from line {first} to line {last}"
        )
    start = _seconds(lines[first - 1])
    end = None if last == len(lines) else _seconds(lines[last])
    if (int(plays["start"]), None if plays["end"] is None else int(plays["end"])) != (
        start,
        end,
    ):
        return (
            f"its video part of {video} must play the lines it quotes: from "
            f"start={start}, line {first}'s time, "
            + (
                f"with no end, since line {last} is the last"
                if end is None
                else f"to end={end}, the time of line {last + 1}, the line after"
            )
        )
    try:
        await download(
            f"{settings.oembed_url}?"
            + urlencode({"url": f"{settings.video_url}{video}", "format": "json"}),
            settings,
            transport,
        )
    except SourceUnreadable as error:
        return (
            f"YouTube's oEmbed doesn't confirm that video {video} exists and may be "
            f"embedded: {error}. Show another video, or none"
        )
    return None


async def _saved_image_fails(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, shown: SavedImage
) -> str | None:
    """Why shown isn't the embed of an image the user saved with its Source line under
    it, none when it is"""
    embed = _SAVED.fullmatch(shown.line)
    if embed is None:
        return (
            "it shows a saved image other than as ![[<its file>]] alone on its line, "
            f"its Source line right under it: {shown.line[:_LONGEST_SHOWN]}"
        )
    read = await get_user_image(sessions, run_id, embed["id"])
    if read is None:
        return (
            f"it shows {embed['id']}, which isn't an image you saved. Save one with "
            "save_image and show the file it saves"
        )
    if shown.under != source_line(read):
        return (
            f"it shows {embed['id']} without its Source line right under it, which "
            f"must be: {source_line(read)}"
        )
    return None


def _added(
    root: Path, page: str, before: str
) -> Counter[MediaBlock | WebMedia | SavedImage]:
    """The media page under root shows that it didn't as before"""
    text = (root / page).read_text(encoding="utf-8", errors="surrogateescape")
    if text == before:
        return Counter()
    return Counter(_visuals(text)) - Counter(_visuals(before))


async def visuals_traced(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    settings: SourcesSettings,
    transport: httpx.AsyncBaseTransport,
    root: Path,
    pages: Mapping[str, str],
    removed: Collection[str],
) -> dict[str, list[str]]:
    """Why each of pages under root fails: it adds more than settings.max_video_parts
    video parts, or media no source traces, such as HTML media that isn't a video part
    playing the lines it quotes of a video the user read, an image from the web, or a
    saved image without its Source line"""
    failures: dict[str, list[str]] = {}
    for page, before in pages.items():
        added = await asyncio.to_thread(_added, root, page, before)
        parts = sum(
            count for visual, count in added.items() if isinstance(visual, MediaBlock)
        )
        if parts > settings.max_video_parts:
            failures[page] = [
                (
                    f"it adds {parts} video parts, more than the "
                    f"{settings.max_video_parts} a page may add. Keep the ones that "
                    "explain the most"
                )
            ]
            continue
        reasons = []
        for visual in added:
            match visual:
                case MediaBlock():
                    reason = await _video_part_fails(
                        sessions, run_id, settings, transport, visual
                    )
                case WebMedia():
                    reason = (
                        f"it shows media from the web that no source traces: "
                        f"{visual.shown[:_LONGEST_SHOWN]}. Save an image with "
                        "save_image and show the file it saves, show a YouTube video "
                        f"as a video part, or leave it out. {_form(settings)}"
                    )
                case SavedImage():
                    reason = await _saved_image_fails(sessions, run_id, visual)
            if reason is not None:
                reasons.append(reason)
        if reasons:
            failures[page] = reasons
    return failures
