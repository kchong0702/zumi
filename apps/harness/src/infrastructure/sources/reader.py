import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine
from youtube_transcript_api import FetchedTranscript

from src.core.config import SourcesSettings
from src.infrastructure.persistence import (
    SourceKind,
    SourceRead,
    create_source_read,
    get_scope_source,
    update_uncited_sources,
)
from src.infrastructure.sources.errors import SourceUnreadable
from src.infrastructure.sources.fetch import download
from src.infrastructure.sources.lines import (
    file_lines,
    snapshot_text,
    source_id,
    text_sha256,
)
from src.infrastructure.sources.pages import page_lines
from src.infrastructure.sources.sandboxed import Sandbox, pdf_lines, rendered_page
from src.infrastructure.sources.snapshots import cited, snapshot_path, write_snapshot
from src.infrastructure.sources.transcripts import caption_lines
from src.infrastructure.sources.types import Extracted
from src.infrastructure.sources.urls import (
    arxiv_paper,
    canonical,
    github_raw,
    youtube_video,
)

StoreRaw = Callable[[str, str, bytes, bool], Awaitable[str | None]]
"""Keeps a raw file by its SHA-256, given its media type and whether the user gave it,
and returns its link, none when it could not be kept"""

Captions = Callable[[str, Sequence[str]], FetchedTranscript]
"""A YouTube video's captions in the first of the languages it has"""

_HTML = ("text/html", "application/xhtml+xml")
"""The media types of a web page"""

_TEXT = ("application/json", "application/javascript", "application/xml")
"""The media types besides text/* that are read as plain text, line by line"""


class _Fetched(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    extracted: Extracted
    """The source's text, split once"""

    raw: bytes
    """The file the text came from"""

    media_type: str
    """The raw file's media type"""

    final_url: str | None = None
    """The address the file came from after redirects, none when no HTTP fetch read
    it"""

    status: int | None = None
    """The HTTP status of that fetch"""


class SourceReader:
    def __init__(
        self,
        engine: AsyncEngine,
        run_id: str,
        settings: SourcesSettings,
        transport: httpx.AsyncBaseTransport,
        captions: Captions,
        sandbox: Sandbox | None,
        store_raw: StoreRaw | None,
        wiki: Path | None,
    ) -> None:
        """Reads the sources of one of run_id's research calls into snapshots in wiki,
        recording each read in the ledger and keeping raw files with store_raw"""
        self._engine = engine
        """The harness's database, which holds the ledger"""

        self._run_id = run_id
        """The run reading the sources"""

        self._scope_id = uuid4().hex
        """The research call reading them, which scopes reusing and dropping reads"""

        self._settings = settings
        """Limits on fetching and reading a source"""

        self._transport = transport
        """How sources are fetched"""

        self._captions = captions
        """Where a video's captions come from"""

        self._sandbox = sandbox
        """The run's extraction sandbox, none when the harness has no sandboxes"""

        self._store_raw = store_raw
        """Keeps raw files, none for a run that can't reach the Zumi API"""

        self._wiki = wiki
        """The run's checkout of the user's wiki, none without one"""

        self._recorded: set[str] = set()
        """The ids of the snapshots this research call recorded in the ledger"""

        self._written: dict[str, tuple[SourceRead, tuple[int, ...]]] = {}
        """The snapshots this reader wrote into the wiki, by id, with the lines whose
        maths a model read"""

    async def _page(self, url: str, content: bytes) -> tuple[Extracted, bytes]:
        """The text of the web page at url and the HTML it came from, rendered by the
        sandbox's browser when the page shows no text without JavaScript"""
        extracted = await asyncio.to_thread(
            page_lines, content, url, self._settings.split_chars
        )
        if extracted.lines:
            return extracted, content
        if self._sandbox is None:
            raise SourceUnreadable(
                f"{url} shows no text without JavaScript, and this run has no sandbox "
                "to run it in"
            )
        rendered = await rendered_page(self._sandbox, url, self._settings)
        return await asyncio.to_thread(
            page_lines, rendered, url, self._settings.split_chars
        ), rendered

    async def _file(self, url: str, media_type: str, content: bytes) -> Extracted:
        """The text of a file of media_type from url, read by its kind"""
        if media_type == "application/pdf":
            if self._sandbox is None:
                raise SourceUnreadable(
                    f"{url} is a PDF, and this run has no sandbox to read it in"
                )
            return await pdf_lines(self._sandbox, content, self._settings)
        if media_type.startswith("text/") or media_type in _TEXT:
            return Extracted(
                kind=SourceKind.code,
                lines=tuple(file_lines(content.decode(errors="replace"))),
                extractor="lines",
            )
        raise SourceUnreadable(
            f"{url} is {media_type or 'of no media type'}, which can't be read"
        )

    async def _fetch(self, url: str) -> _Fetched:
        """Fetches url and reads its text, by the kind of source it is"""
        video = youtube_video(url)
        if video is not None:
            try:
                async with asyncio.timeout(self._settings.fetch_timeout_s):
                    fetched = await asyncio.to_thread(
                        self._captions, video, self._settings.transcript_languages
                    )
            except TimeoutError:
                raise SourceUnreadable(
                    f"YouTube took longer than {self._settings.fetch_timeout_s} seconds"
                ) from None
            extracted, raw = caption_lines(fetched)
            return _Fetched(extracted=extracted, raw=raw, media_type="application/json")
        paper = arxiv_paper(url)
        if paper is not None:
            try:
                downloaded = await download(
                    f"https://arxiv.org/html/{paper}", self._settings, self._transport
                )
                extracted, raw = await self._page(
                    downloaded.final_url, downloaded.content
                )
            except SourceUnreadable:
                downloaded = await download(
                    f"https://arxiv.org/pdf/{paper}", self._settings, self._transport
                )
                extracted = await self._file(url, "application/pdf", downloaded.content)
                raw = downloaded.content
            return _Fetched(
                extracted=extracted,
                raw=raw,
                media_type=downloaded.media_type,
                final_url=downloaded.final_url,
                status=downloaded.status,
            )
        downloaded = await download(
            github_raw(url) or url, self._settings, self._transport
        )
        if downloaded.media_type in _HTML:
            extracted, raw = await self._page(downloaded.final_url, downloaded.content)
        else:
            extracted = await self._file(
                downloaded.final_url, downloaded.media_type, downloaded.content
            )
            raw = downloaded.content
        if github_raw(url) is not None:
            extracted = extracted.model_copy(update={"kind": SourceKind.code})
        return _Fetched(
            extracted=extracted,
            raw=raw,
            media_type=downloaded.media_type,
            final_url=downloaded.final_url,
            status=downloaded.status,
        )

    async def read(self, url: str, tool_call_id: str, from_user: bool) -> SourceRead:
        """The snapshot of url that tool_call_id read, or the one this research call
        read of the same address earlier; raises SourceUnreadable when no text could be
        read"""
        asked = canonical(url)
        earlier = await get_scope_source(self._engine, self._scope_id, asked)
        if earlier is not None:
            return earlier
        fetched = await self._fetch(url)
        lines = tuple(line.replace("\x00", "") for line in fetched.extracted.lines)
        if not any(line.strip() for line in lines):
            raise SourceUnreadable(f"No text could be read from {url}")
        text = snapshot_text(lines)
        sha256 = text_sha256(text)
        read = SourceRead(
            run_id=self._run_id,
            scope_id=self._scope_id,
            tool_call_id=tool_call_id,
            kind=fetched.extracted.kind,
            url=url,
            final_url=fetched.final_url,
            canonical_url=asked,
            status=fetched.status,
            source_id=source_id(sha256),
            sha256=sha256,
            extractor=fetched.extracted.extractor,
            title=fetched.extracted.title,
            from_user=from_user,
            raw_url=None
            if self._store_raw is None
            else await self._store_raw(
                hashlib.sha256(fetched.raw).hexdigest(),
                fetched.media_type,
                fetched.raw,
                from_user,
            ),
            text=text,
            fetched_at=datetime.now(UTC),
        )
        await create_source_read(self._engine, read)
        self._recorded.add(read.source_id)
        if self._wiki is not None and write_snapshot(
            self._wiki, read, fetched.extracted.machine_read
        ):
            self._written[read.source_id] = (read, fetched.extracted.machine_read)
        return read

    async def record_snippet(
        self, tool_call_id: str, url: str, title: str, text: str
    ) -> None:
        """Records a search result's text as read but partial, with no snapshot"""
        await create_source_read(
            self._engine,
            SourceRead(
                run_id=self._run_id,
                scope_id=self._scope_id,
                tool_call_id=tool_call_id,
                kind=SourceKind.snippet,
                url=url,
                final_url=None,
                canonical_url=canonical(url),
                status=None,
                source_id=None,
                sha256=None,
                extractor=None,
                title=title,
                from_user=False,
                raw_url=None,
                text=text,
                fetched_at=datetime.now(UTC),
            ),
        )

    def keep_cited_snapshots(self, answer: str) -> None:
        """Leaves in the wiki only the snapshots this reader wrote that answer or a wiki
        page cites, writing back any it removed earlier that one now cites"""
        if self._wiki is None:
            return
        kept = cited(self._wiki, answer)
        for written_id, (read, machine_read) in self._written.items():
            if written_id in kept:
                write_snapshot(self._wiki, read, machine_read)
            else:
                snapshot_path(self._wiki, written_id).unlink(missing_ok=True)

    async def drop_uncited(self, answer: str) -> None:
        """Drops the text of this research call's reads that neither answer nor any wiki
        page cites"""
        if self._recorded:
            await update_uncited_sources(
                self._engine, self._scope_id, cited(self._wiki, answer)
            )
