import re
from datetime import timedelta
from functools import partial
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.core.config import SourceRefreshSettings, SourcesSettings
from src.infrastructure.persistence import (
    ResearchSourceCheckState,
    ResearchSourceCheckStatus,
    ScheduledJob,
    create_source_version,
    get_checked_source,
)
from src.infrastructure.sources.citations import claims
from src.infrastructure.sources.errors import SourceUnreadable
from src.infrastructure.sources.reader import Captions, SourceReader

OUTDATED = "[outdated]"
"""What opens the highlight, ==[outdated] …==, code puts on a claim of a page that a
refresh run left citing the old snapshot"""

_LINE_MARKS = re.compile(
    r"(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+(?:\[[ xX]\][ \t]+)?|[0-9]+[.)][ \t]+)*"
)
"""The heading, quote, list and task marks that open a line"""


def _moved(
    old_lines: list[str], new_id: str, new_lines: list[str], citation: re.Match[str]
) -> str:
    """citation citing the first place new_lines holds its lines of old_lines word for
    word, together and in the same order, else as it is"""
    first = int(citation.group(1))
    last = int(citation.group(2) or first)
    if not 1 <= first <= last <= len(old_lines):
        return citation.group(0)
    cited = old_lines[first - 1 : last]
    start = next(
        (
            index
            for index in range(len(new_lines) - len(cited) + 1)
            if new_lines[index : index + len(cited)] == cited
        ),
        None,
    )
    if start is None:
        return citation.group(0)
    if len(cited) == 1:
        return f"[{new_id}:{start + 1}]"
    return f"[{new_id}:{start + 1}-{start + len(cited)}]"


def moved_citations(
    page: str, old_id: str, old_lines: list[str], new_id: str, new_lines: list[str]
) -> str:
    """page with each citation of old_id whose lines new_lines holds word for word,
    together and in the same order, citing their first such place in new_id"""
    return re.sub(
        rf"\[{old_id}:([0-9]+)(?:-([0-9]+))?\]",
        partial(_moved, old_lines, new_id, new_lines),
        page,
    )


def outdated_claims(page: str, old_ids: list[str]) -> str:
    """page with each claim that cites any of old_ids, after the marks that open its
    line, highlighted as ==[outdated] …==, unless it already is"""
    for claim in reversed(claims(page)):
        start = _LINE_MARKS.match(page, claim.end - len(claim.text)).end()
        if any(
            citation.source_id in old_ids for citation in claim.citations
        ) and not page.startswith(f"=={OUTDATED}", start):
            page = f"{page[:start]}=={OUTDATED} {page[start : claim.end]}=={page[claim.end :]}"
    return page


class ResearchSourceChecker:
    def __init__(
        self,
        engine: AsyncEngine,
        sources: SourcesSettings,
        settings: SourceRefreshSettings,
        transport: httpx.AsyncBaseTransport,
        captions: Captions,
    ) -> None:
        """Checks whether cited sources still have their newest version's text, without
        a model, a sandbox or the wiki"""
        self._engine = engine
        """The harness's database, which holds the ledger"""

        self._sources = sources
        """Limits on fetching and reading a source"""

        self._settings = settings
        """How often sources are checked"""

        self._transport = transport
        """How sources are fetched"""

        self._captions = captions
        """Where a video's captions come from"""

    async def check(
        self, connection: AsyncConnection, job: ScheduledJob
    ) -> ScheduledJob | None:
        """Runs a check_research_source job, adding a version and a refresh for each
        user citing an older one when the source's text changed, and returns the job
        with what the check found, or none once the source is gone"""
        source_id = UUID(job.subject)
        source = await get_checked_source(connection, source_id)
        if source is None:
            return None
        state = ResearchSourceCheckState.model_validate(job.state)
        try:
            fresh = await SourceReader(
                self._engine,
                "",
                self._sources,
                self._transport,
                self._captions,
                None,
                None,
                None,
                None,
                None,
            ).check(
                source.address,
                source.snapshot_id,
                state.etag if state.snapshot_id == source.snapshot_id else None,
                state.last_modified
                if state.snapshot_id == source.snapshot_id
                else None,
            )
        except SourceUnreadable:
            fresh = None
        if (
            fresh is not None
            and fresh.changed_to is not None
            and not await create_source_version(connection, source_id, fresh.changed_to)
        ):
            fresh = None
        status = (
            ResearchSourceCheckStatus.unreadable
            if fresh is None
            else ResearchSourceCheckStatus.unchanged
            if fresh.changed_to is None
            else ResearchSourceCheckStatus.changed
        )
        return ScheduledJob(
            kind=job.kind,
            subject=job.subject,
            every=min(job.every * 2, timedelta(days=self._settings.max_check_days))
            if status == ResearchSourceCheckStatus.unchanged
            else job.every,
            state=ResearchSourceCheckState(
                status=status,
                snapshot_id=state.snapshot_id
                if fresh is None
                else source.snapshot_id
                if fresh.changed_to is None
                else fresh.changed_to.snapshot_id,
                etag=state.etag if fresh is None else fresh.etag,
                last_modified=state.last_modified
                if fresh is None
                else fresh.last_modified,
            ).model_dump(mode="json"),
        )
