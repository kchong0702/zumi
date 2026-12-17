import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine
from youtube_transcript_api import FetchedTranscript

from src.core.config import SourcesSettings
from src.infrastructure.persistence import (
    PageNote,
    SourceKind,
    SourceRead,
    create_source_read,
    get_scope_source,
    get_user_latest_read,
    get_user_source,
    list_scope_hashes,
    list_scope_sources,
    update_uncited_sources,
)
from src.infrastructure.sources.enums import CheckMethod
from src.infrastructure.sources.errors import SourceUnreadable
from src.infrastructure.sources.fetch import download
from src.infrastructure.sources.images import (
    IMAGE_ID,
    IMAGE_TYPES,
    MEDIA,
    describe_image,
    find_images,
)
from src.infrastructure.sources.lines import (
    file_lines,
    flat,
    line_ranges,
    snapshot_text,
    source_id,
    text_sha256,
)
from src.infrastructure.sources.pages import page_lines
from src.infrastructure.sources.sandboxed import Sandbox, pdf_lines, rendered_page
from src.infrastructure.sources.snapshots import (
    cited,
    held_sha256,
    snapshot_path,
    write_snapshot,
)
from src.infrastructure.sources.transcripts import caption_lines
from src.infrastructure.sources.types import (
    Downloaded,
    Extracted,
    FoundImage,
    Freshness,
)
from src.infrastructure.sources.urls import (
    address_doi,
    arxiv_paper,
    canonical,
    github_raw,
    pinned,
    upload_sha256,
    youtube_video,
)

StoreRaw = Callable[[str, str, bytes, bool], Awaitable[str | None]]
"""Keeps a raw file by its SHA-256, given its media type and whether the user gave it,
and returns its link, none when it could not be kept"""

ReadUpload = Callable[[str, int], Awaitable[tuple[str, bytes]]]
"""The media type and bytes of the file with a SHA-256 that the run's user uploaded,
at most a number of bytes"""

Captions = Callable[[str, Sequence[str]], FetchedTranscript]
"""A YouTube video's captions in the first of the languages it has"""

WriteNote = Callable[[str], Awaitable[str | None]]
"""A short note on what a page of a source's text covers and states, none when it
couldn't be written"""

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

    etag: str | None = None
    """The ETag that fetch's server sent"""

    last_modified: str | None = None
    """The Last-Modified that fetch's server sent"""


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
        read_upload: ReadUpload | None,
        wiki: Path | None,
        write_note: WriteNote | None,
    ) -> None:
        """Reads run_id's sources, links and files its user uploaded with read_upload,
        into snapshots in wiki, recording each read in the ledger under the research
        call that made it, keeping raw files with store_raw and noting each page of a
        long snapshot with write_note"""
        self._engine = engine
        """The harness's database, which holds the ledger"""

        self._run_id = run_id
        """The run reading the sources"""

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

        self._read_upload = read_upload
        """Fetches the files the user uploaded, none for a run that can't reach the
        Zumi API"""

        self._wiki = wiki
        """The run's checkout of the user's wiki, none without one"""

        self._write_note = write_note
        """Writes a page's note, none for a reader that writes no notes"""

        self._written: set[str] = set()
        """The ids of the snapshots this reader wrote into the wiki as new files"""

        self._images: set[Path] = set()
        """The images this reader saved into the wiki as new files"""

        self._noting: dict[str, asyncio.Task[tuple[PageNote, ...]]] = {}
        """The noting of each text's pages this reader started, by the text's SHA-256,
        so a text is noted once a run"""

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

    async def _file(
        self, url: str, media_type: str, content: bytes, max_pages: int | None
    ) -> Extracted:
        """The text of a file of media_type from url, read by its kind, a PDF only
        when it has at most max_pages pages"""
        if media_type == "application/pdf":
            if self._sandbox is None:
                raise SourceUnreadable(
                    f"{url} is a PDF, and this run has no sandbox to read it in"
                )
            return await pdf_lines(self._sandbox, content, self._settings, max_pages)
        if media_type.startswith("text/") or media_type in _TEXT:
            return Extracted(
                kind=SourceKind.code,
                lines=tuple(file_lines(content.decode(errors="replace"))),
                extractor="lines",
            )
        raise SourceUnreadable(
            f"{url} is {media_type or 'of no media type'}, which can't be read: only "
            "web pages, PDFs, code and plain text can"
        )

    async def _upload(self, url: str, sha256: str) -> _Fetched:
        """Fetches the file the user uploaded with sha256 and reads its text, by its
        kind, within the limits on uploads"""
        if self._read_upload is None:
            raise SourceUnreadable(
                f"{url} is a file the user uploaded, and this run can't reach the Zumi "
                "API that keeps it"
            )
        media_type, content = await self._read_upload(
            sha256, self._settings.upload_max_bytes
        )
        extracted = (
            await asyncio.to_thread(
                page_lines, content, url, self._settings.split_chars
            )
            if media_type in _HTML
            else await self._file(
                url, media_type, content, self._settings.upload_max_pages
            )
        )
        return _Fetched(extracted=extracted, raw=content, media_type=media_type)

    async def _fetch(self, url: str) -> _Fetched:
        """Fetches url and reads its text, by the kind of source it is"""
        sha256 = upload_sha256(url)
        if sha256 is not None:
            return await self._upload(url, sha256)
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
                extracted = await self._file(
                    url, "application/pdf", downloaded.content, None
                )
                raw = downloaded.content
            return _Fetched(
                extracted=extracted,
                raw=raw,
                media_type=downloaded.media_type,
                final_url=downloaded.final_url,
                status=downloaded.status,
            )
        return await self._downloaded(
            url,
            await download(github_raw(url) or url, self._settings, self._transport),
        )

    async def _downloaded(self, url: str, downloaded: Downloaded) -> _Fetched:
        """The text of the file downloaded from url, by the kind of file it is"""
        if downloaded.media_type in _HTML:
            extracted, raw = await self._page(downloaded.final_url, downloaded.content)
        else:
            extracted = await self._file(
                downloaded.final_url, downloaded.media_type, downloaded.content, None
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
            etag=downloaded.etag,
            last_modified=downloaded.last_modified,
        )

    async def _page_note(
        self,
        write_note: WriteNote,
        notes: asyncio.Semaphore,
        lines: tuple[str, ...],
        start: int,
        end: int,
    ) -> str | None:
        """The note write_note writes on at most [sources] page_chars characters of the
        page of lines from start to end, on one line, once notes lets it"""
        async with notes:
            note = await write_note(
                "\n".join(lines[start - 1 : end])[: self._settings.page_chars]
            )
        return None if note is None else flat(note.replace("\x00", "")) or None

    async def _pages(self, sha256: str, lines: tuple[str, ...]) -> tuple[PageNote, ...]:
        """The pages of lines, the text with sha256, with the notes of the user's last
        fetch of it, the first max_noted_pages noted where it has none"""
        ranges = line_ranges(lines, self._settings.page_chars)
        if len(ranges) == 1:
            return ()
        known = await get_user_source(self._engine, self._run_id, source_id(sha256))
        notes = {
            (page.start, page.end): page.note
            for page in (
                known.pages if known is not None and known.sha256 == sha256 else ()
            )
        }
        if self._write_note is not None:
            missing = [
                page
                for page in ranges[: self._settings.max_noted_pages]
                if notes.get(page) is None
            ]
            semaphore = asyncio.Semaphore(self._settings.max_concurrent_notes)
            written = await asyncio.gather(
                *(
                    self._page_note(self._write_note, semaphore, lines, start, end)
                    for start, end in missing
                )
            )
            notes |= dict(zip(missing, written, strict=True))
        return tuple(
            PageNote(start=start, end=end, note=notes.get((start, end)))
            for start, end in ranges
        )

    def _write(self, read: SourceRead) -> None:
        """Writes read's snapshot into the wiki, noting it when it made a new file"""
        if self._wiki is not None and write_snapshot(self._wiki, read):
            self._written.add(read.source_id)

    async def read(
        self, url: str, scope_id: str, tool_call_id: str, from_user: bool
    ) -> SourceRead:
        """The snapshot of url that tool_call_id of the research call scope_id read, or
        the one that research call read of the same address earlier, with the page
        notes of the user's earlier fetch of the same text or new ones; raises
        SourceUnreadable when no text could be read"""
        asked = canonical(url)
        earlier = await get_scope_source(self._engine, scope_id, asked)
        if earlier is not None:
            self._write(earlier)
            return earlier
        fetched = await self._fetch(url)
        lines = tuple(line.replace("\x00", "") for line in fetched.extracted.lines)
        if not any(line.strip() for line in lines):
            raise SourceUnreadable(f"No text could be read from {url}")
        text = snapshot_text(lines)
        sha256 = text_sha256(text)
        held = await list_scope_hashes(self._engine, scope_id, source_id(sha256))
        if self._wiki is not None:
            held.add(held_sha256(self._wiki, source_id(sha256)) or sha256)
        if held - {sha256}:
            raise SourceUnreadable(
                f"Another text has the id {source_id(sha256)} that {url}'s text gets, "
                "so it can't be cited"
            )
        noting = self._noting.get(sha256)
        if noting is None:
            noting = asyncio.create_task(self._pages(sha256, lines))
            self._noting[sha256] = noting
        read = SourceRead(
            run_id=self._run_id,
            scope_id=scope_id,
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
            author=None,
            licence=None,
            from_user=from_user,
            raw_url=None
            if self._store_raw is None or upload_sha256(url) is not None
            else await self._store_raw(
                hashlib.sha256(fetched.raw).hexdigest(),
                fetched.media_type,
                fetched.raw,
                from_user,
            ),
            text=text,
            machine_read=fetched.extracted.machine_read,
            doi=address_doi(url)
            or address_doi(fetched.final_url or url)
            or fetched.extracted.doi,
            fetched_at=datetime.now(UTC),
            reused=False,
            etag=fetched.etag,
            last_modified=fetched.last_modified,
            raw_sha256=hashlib.sha256(fetched.raw).hexdigest(),
            pages=await asyncio.shield(noting),
        )
        await create_source_read(self._engine, read)
        self._write(read)
        return read

    async def check(self, read: SourceRead) -> Freshness:
        """Whether read's source still has read's text, reading it again only when its
        address pins no version, its server doesn't answer that it is not modified and
        it sends another raw file; records nothing, and raises SourceUnreadable when
        the source can't be read"""
        if pinned(read.url):
            return Freshness(decided_by=CheckMethod.pinned, changed_to=None)
        if youtube_video(read.url) is None and arxiv_paper(read.url) is None:
            downloaded = await download(
                github_raw(read.url) or read.url,
                self._settings,
                self._transport,
                read.etag,
                read.last_modified,
            )
            if downloaded.status == HTTPStatus.NOT_MODIFIED:
                return Freshness(decided_by=CheckMethod.not_modified, changed_to=None)
            if hashlib.sha256(downloaded.content).hexdigest() == read.raw_sha256:
                return Freshness(decided_by=CheckMethod.same_file, changed_to=None)
            fetched = await self._downloaded(read.url, downloaded)
        else:
            fetched = await self._fetch(read.url)
            if hashlib.sha256(fetched.raw).hexdigest() == read.raw_sha256:
                return Freshness(decided_by=CheckMethod.same_file, changed_to=None)
        changed_to = source_id(
            text_sha256(
                snapshot_text(
                    tuple(line.replace("\x00", "") for line in fetched.extracted.lines)
                )
            )
        )
        return Freshness(
            decided_by=CheckMethod.text,
            changed_to=None if changed_to == read.source_id else changed_to,
        )

    async def reuse(
        self, snapshot_id: str, scope_id: str, tool_call_id: str
    ) -> tuple[SourceRead, SourceRead]:
        """The user's last fetch of snapshot_id, recorded as read by tool_call_id, and
        their latest fetch of its address; raises SourceUnreadable when none is kept"""
        held = next(
            (
                read
                for read in await list_scope_sources(self._engine, scope_id)
                if read.source_id == snapshot_id
            ),
            None,
        )
        read = held or await get_user_source(self._engine, self._run_id, snapshot_id)
        if read is None:
            raise SourceUnreadable(
                f"No text of {snapshot_id} is kept, so read its address with "
                "fetch_source"
            )
        if held is None:
            read = read.model_copy(
                update={
                    "run_id": self._run_id,
                    "scope_id": scope_id,
                    "tool_call_id": tool_call_id,
                    "reused": True,
                }
            )
            await create_source_read(self._engine, read)
            self._write(read)
        latest = await get_user_latest_read(
            self._engine, self._run_id, read.canonical_url
        )
        return read, latest or read

    async def record_snippet(
        self, scope_id: str, tool_call_id: str, url: str, title: str, text: str
    ) -> None:
        """Records a search result's text as read but partial, with no snapshot"""
        await create_source_read(
            self._engine,
            SourceRead(
                run_id=self._run_id,
                scope_id=scope_id,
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
                author=None,
                licence=None,
                from_user=False,
                raw_url=None,
                text=text,
                machine_read=(),
                doi=None,
                fetched_at=datetime.now(UTC),
                reused=False,
            ),
        )

    async def find_images(
        self, library: Literal["commons", "openverse"], query: str, gif: bool
    ) -> list[FoundImage]:
        """The images library finds for query, only GIFs when gif; raises
        SourceUnreadable when it can't be searched"""
        return await find_images(library, query, gif, self._settings, self._transport)

    async def save_image(
        self,
        library: Literal["commons", "openverse"],
        image: str,
        scope_id: str,
        tool_call_id: str,
    ) -> tuple[SourceRead, Path]:
        """Saves the image whose id in library is image into the wiki, named by its
        file's hash, recording it with its author and licence as library describes
        it, and returns the record and the file; raises SourceUnreadable when it
        can't"""
        if self._wiki is None:
            raise SourceUnreadable("This run has no wiki to save an image in")
        found = await describe_image(library, image, self._settings, self._transport)
        downloaded = await download(found.file_url, self._settings, self._transport)
        extension = IMAGE_TYPES.get(downloaded.media_type)
        if extension is None:
            raise SourceUnreadable(
                f"{found.file_url} is {downloaded.media_type or 'of no media type'}, "
                "which isn't an image a note can show"
            )
        sha256 = hashlib.sha256(downloaded.content).hexdigest()
        read = SourceRead(
            run_id=self._run_id,
            scope_id=scope_id,
            tool_call_id=tool_call_id,
            kind=SourceKind.image,
            url=found.page_url,
            final_url=downloaded.final_url,
            canonical_url=canonical(found.page_url),
            status=downloaded.status,
            source_id=f"img_{sha256[:12]}",
            sha256=sha256,
            extractor=None,
            title=found.title,
            author=found.author,
            licence=found.licence,
            from_user=False,
            raw_url=None,
            text=None,
            machine_read=(),
            doi=None,
            fetched_at=datetime.now(UTC),
            reused=False,
        )
        path = self._wiki / MEDIA / f"{read.source_id}.{extension}"
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(downloaded.content)
            self._images.add(path)
        await create_source_read(self._engine, read)
        return read, path

    async def reads(self, scope_id: str) -> list[SourceRead]:
        """The reads of snapshots by the research call scope_id whose text the ledger
        still keeps, oldest first"""
        return await list_scope_sources(self._engine, scope_id)

    async def snapshots(self, scope_id: str) -> dict[str, list[str]]:
        """The lines of each snapshot the research call scope_id read, by id, from the
        ledger"""
        return {
            read.source_id: read.text.split("\n")
            for read in await list_scope_sources(self._engine, scope_id)
            if read.source_id is not None and read.text is not None
        }

    async def keep_cited_snapshots(self, scope_id: str) -> None:
        """Leaves in the wiki only the snapshots and images this reader wrote that a
        wiki page names, and writes each snapshot the research call scope_id read that
        one cites from the ledger when the wiki lacks it"""
        if self._wiki is None:
            return
        kept = cited(self._wiki, "")
        for read in await list_scope_sources(self._engine, scope_id):
            if read.source_id in kept:
                self._write(read)
        for written_id in self._written - kept:
            snapshot_path(self._wiki, written_id).unlink(missing_ok=True)
        shown = cited(self._wiki, "", IMAGE_ID)
        for path in self._images:
            if path.stem not in shown:
                path.unlink(missing_ok=True)

    async def drop_uncited(self, scope_id: str, answer: str) -> None:
        """Drops the text of the research call scope_id's reads that neither answer nor
        any wiki page cites"""
        await update_uncited_sources(self._engine, scope_id, cited(self._wiki, answer))
