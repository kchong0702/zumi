import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from youtube_transcript_api import FetchedTranscript

from src.core.config import SourcesSettings
from src.features.sources.enums import SourceKind
from src.features.sources.repository import (
    create_read,
    create_source_read,
    get_newer_version,
    get_run_read,
    get_snapshot_notes,
    get_user_source,
    list_older_texts,
    list_run_sources,
    update_cited_reads,
)
from src.features.sources.schemas import (
    PageNote,
    Snapshot,
    SourceRead,
    SourceVersion,
)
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
from src.infrastructure.sources.sandboxed import Sandbox, document_lines, rendered_page
from src.infrastructure.sources.schemas import (
    Downloaded,
    Extracted,
    FoundImage,
    Freshness,
)
from src.infrastructure.sources.snapshots import (
    cited,
    held_sha256,
    snapshot_path,
    write_snapshot,
)
from src.infrastructure.sources.transcripts import caption_lines
from src.infrastructure.sources.urls import (
    address_doi,
    arxiv_paper,
    canonical,
    github_raw,
    public_address,
    upload_sha256,
    youtube_video,
)
from src.shared.author.enums import Author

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

_DOCUMENTS: dict[str, Literal[SourceKind.pdf, SourceKind.word]] = {
    "application/pdf": SourceKind.pdf,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
        SourceKind.word
    ),
}
"""The media types Docling reads, and the kind of source each is"""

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


class SourceReader:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        run_id: UUID | None,
        settings: SourcesSettings,
        transport: httpx.AsyncBaseTransport,
        captions: Captions,
        sandbox: Sandbox | None,
        store_raw: StoreRaw | None,
        read_upload: ReadUpload | None,
        wiki: Path | None,
        write_note: WriteNote | None,
    ) -> None:
        """Reads run_id's sources and uploads into snapshots in wiki and the ledger,
        keeping raw files with store_raw and noting long ones' pages with write_note"""
        self._sessions = sessions
        """The harness's database, which holds the ledger"""

        self._run_id = run_id
        """The run reading the sources, none for a check outside a run"""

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
        document = _DOCUMENTS.get(media_type)
        if document is not None:
            if self._sandbox is None:
                raise SourceUnreadable(
                    f"{url} is a PDF or Word document, and this run has no sandbox to "
                    "read it in"
                )
            return await document_lines(
                self._sandbox, document, content, self._settings, max_pages
            )
        if media_type.startswith("text/") or media_type in _TEXT:
            return Extracted(
                kind=SourceKind.code,
                lines=tuple(file_lines(content.decode(errors="replace"))),
            )
        raise SourceUnreadable(
            f"{url} is {media_type or 'of no media type'}, which can't be read: only "
            "web pages, PDFs, Word documents, code and plain text can"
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
        """The pages of lines, the text with sha256, with the notes its snapshot has,
        the first max_noted_pages noted where it has none"""
        ranges = line_ranges(lines, self._settings.page_chars)
        if len(ranges) == 1:
            return ()
        notes = {
            (page.start, page.end): page.note
            for page in await get_snapshot_notes(
                self._sessions, source_id(sha256), sha256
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

    async def aclose(self) -> None:
        """Stops the noting still going on once the run ended, which no read waits
        for"""
        for noting in self._noting.values():
            noting.cancel()
        await asyncio.gather(*self._noting.values(), return_exceptions=True)

    def _write(self, read: SourceRead) -> None:
        """Writes read's snapshot into the wiki, noting it when it made a new file"""
        if self._wiki is not None and write_snapshot(self._wiki, read):
            self._written.add(read.snapshot_id)

    async def read(self, url: str, from_user: bool) -> SourceRead:
        """The snapshot of url the run read, pages noted, or its earlier read of url when
        up to date; raises SourceUnreadable for no text or another text with its id"""
        asked = canonical(url)
        earlier = await get_run_read(self._sessions, self._run_id, asked)
        if (
            earlier is not None
            and await get_newer_version(self._sessions, earlier) is None
        ):
            self._write(earlier)
            return earlier
        fetched = await self._fetch(url)
        lines = tuple(line.replace("\x00", "") for line in fetched.extracted.lines)
        if not any(line.strip() for line in lines):
            raise SourceUnreadable(f"No text could be read from {url}")
        text = snapshot_text(lines)
        sha256 = text_sha256(text)
        clash = SourceUnreadable(
            f"Another text has the id {source_id(sha256)} that {url}'s text gets, so "
            "it can't be cited"
        )
        if self._wiki is not None and held_sha256(
            self._wiki, source_id(sha256)
        ) not in (None, sha256):
            raise clash
        noting = self._noting.get(sha256)
        if noting is None:
            noting = asyncio.create_task(self._pages(sha256, lines))
            self._noting[sha256] = noting
        file_id = hashlib.sha256(fetched.raw).hexdigest()
        kept = (
            self._store_raw is not None
            and upload_sha256(url) is None
            and await self._store_raw(
                file_id, fetched.media_type, fetched.raw, from_user
            )
        )
        read = await create_source_read(
            self._sessions,
            Snapshot(
                snapshot_id=source_id(sha256),
                hash=sha256,
                kind=fetched.extracted.kind,
                title=fetched.extracted.title,
                author=None,
                licence=None,
                doi=address_doi(url)
                or address_doi(fetched.final_url or url)
                or fetched.extracted.doi,
                text=text,
                page_notes=await asyncio.shield(noting),
                ocr_lines=fetched.extracted.machine_read,
            ),
            run_id=self._run_id,
            address=public_address(url),
            normalized_address=asked,
            found_by=Author.user if from_user else Author.agent,
            read_at=datetime.now(UTC),
            file_id=file_id if kept else None,
        )
        if read is None:
            raise clash
        self._write(read)
        return read

    async def check(
        self,
        address: str,
        snapshot_id: str,
        etag: str | None,
        last_modified: str | None,
    ) -> Freshness:
        """The text address has now as a snapshot, unless it is snapshot_id's or the
        server says the file is as it last sent it, without recording anything;
        raises SourceUnreadable when the source can't be read or has no text"""
        downloaded = None
        if youtube_video(address) is None and arxiv_paper(address) is None:
            downloaded = await download(
                github_raw(address) or address,
                self._settings,
                self._transport,
                etag,
                last_modified,
            )
            if downloaded.status == HTTPStatus.NOT_MODIFIED:
                return Freshness(
                    changed_to=None, etag=etag, last_modified=last_modified
                )
        fetched = (
            await self._fetch(address)
            if downloaded is None
            else await self._downloaded(address, downloaded)
        )
        lines = tuple(line.replace("\x00", "") for line in fetched.extracted.lines)
        if not any(line.strip() for line in lines):
            raise SourceUnreadable(f"No text could be read from {address}")
        text = snapshot_text(lines)
        sha256 = text_sha256(text)
        return Freshness(
            changed_to=None
            if source_id(sha256) == snapshot_id
            else Snapshot(
                snapshot_id=source_id(sha256),
                hash=sha256,
                kind=fetched.extracted.kind,
                title=fetched.extracted.title,
                author=None,
                licence=None,
                doi=address_doi(address)
                or address_doi(fetched.final_url or address)
                or fetched.extracted.doi,
                text=text,
                page_notes=await self._pages(sha256, lines),
                ocr_lines=fetched.extracted.machine_read,
            ),
            etag=None if downloaded is None else downloaded.etag,
            last_modified=None if downloaded is None else downloaded.last_modified,
        )

    async def reuse(self, snapshot_id: str) -> tuple[SourceRead, SourceVersion | None]:
        """The run's read of snapshot_id, else the user's latest, recorded as read by
        the run now, and the newer version of its source with other text, if any;
        raises SourceUnreadable when the user read no such source"""
        held = next(
            (
                read
                for read in await list_run_sources(self._sessions, self._run_id)
                if read.snapshot_id == snapshot_id
            ),
            None,
        )
        read = held or await get_user_source(self._sessions, self._run_id, snapshot_id)
        if read is None:
            raise SourceUnreadable(
                f"No text of {snapshot_id} is kept, so read its address with "
                "fetch_source"
            )
        if held is None:
            reused = read.model_copy(
                update={"run_id": self._run_id, "read_at": datetime.now(UTC)}
            )
            await create_read(self._sessions, reused)
            self._write(reused)
        return read, await get_newer_version(self._sessions, read)

    async def record_snippet(self, url: str, title: str, text: str) -> None:
        """Records a search result's text as read but partial"""
        sha256 = text_sha256(text)
        await create_source_read(
            self._sessions,
            Snapshot(
                snapshot_id=source_id(sha256),
                hash=sha256,
                kind=SourceKind.snippet,
                title=title,
                author=None,
                licence=None,
                doi=None,
                text=text,
            ),
            run_id=self._run_id,
            address=public_address(url),
            normalized_address=canonical(url),
            found_by=Author.agent,
            read_at=datetime.now(UTC),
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
        image_id = f"img_{sha256[:12]}"
        read = await create_source_read(
            self._sessions,
            Snapshot(
                snapshot_id=image_id,
                hash=sha256,
                kind=SourceKind.image,
                title=found.title,
                author=found.author,
                licence=found.licence,
                doi=None,
                text=None,
            ),
            run_id=self._run_id,
            address=public_address(found.page_url),
            normalized_address=canonical(found.page_url),
            found_by=Author.agent,
            read_at=datetime.now(UTC),
        )
        if read is None:
            raise SourceUnreadable(
                f"Another image has the id {image_id} that this one gets, so it "
                "can't be saved"
            )
        path = self._wiki / MEDIA / f"{image_id}.{extension}"
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(downloaded.content)
            self._images.add(path)
        return read, path

    async def reads(self) -> list[SourceRead]:
        """The sources the run read, oldest first, without search results and
        images"""
        return await list_run_sources(self._sessions, self._run_id)

    async def snapshots(self) -> dict[str, list[str]]:
        """The lines of each source snapshot the run read, by id"""
        return {read.snapshot_id: read.text.split("\n") for read in await self.reads()}

    async def older_snapshots(self) -> dict[str, str]:
        """The id of each older text of the sources the run read, with the id of the
        one it read"""
        return {
            old: read.snapshot_id
            for read in await self.reads()
            for old in await list_older_texts(self._sessions, read)
        }

    async def keep_cited_snapshots(self) -> None:
        """Leaves in the wiki only the snapshots and images this reader wrote that a
        wiki page names, and writes each snapshot the run read that one cites when
        the wiki lacks it"""
        if self._wiki is None:
            return
        kept = cited(self._wiki, "")
        for read in await self.reads():
            if read.snapshot_id in kept:
                self._write(read)
        for written_id in self._written - kept:
            snapshot_path(self._wiki, written_id).unlink(missing_ok=True)
        shown = cited(self._wiki, "", IMAGE_ID)
        for path in self._images:
            if path.stem not in shown:
                path.unlink(missing_ok=True)

    async def mark_cited(self, answer: str) -> None:
        """Marks cited the run's reads of the snapshots answer or any wiki page cites,
        and of the images any wiki page shows"""
        await update_cited_reads(
            self._sessions,
            self._run_id,
            cited(self._wiki, answer) | cited(self._wiki, "", IMAGE_ID),
        )
