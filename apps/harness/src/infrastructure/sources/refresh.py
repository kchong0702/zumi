import re
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import SourceRefreshSettings, SourcesSettings
from src.infrastructure.persistence import (
    DueSource,
    SourceCheck,
    SourceCheckStatus,
    create_or_update_source_check,
    get_kept_source,
    get_source_check,
    list_due_sources,
)
from src.infrastructure.sources.citations import claims
from src.infrastructure.sources.enums import CheckMethod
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


def outdated_claims(page: str, old_id: str) -> str:
    """page with each claim that cites old_id, after the marks that open its line,
    highlighted as ==[outdated] …==, unless it already is"""
    for claim in reversed(claims(page)):
        start = _LINE_MARKS.match(page, claim.end - len(claim.text)).end()
        if any(
            citation.source_id == old_id for citation in claim.citations
        ) and not page.startswith(f"=={OUTDATED}", start):
            page = f"{page[:start]}=={OUTDATED} {page[start : claim.end]}=={page[claim.end :]}"
    return page


def next_check(
    previous: SourceCheck | None,
    user_id: UUID,
    source_id: str,
    status: SourceCheckStatus,
    changed_to: str | None,
    settings: SourceRefreshSettings,
) -> SourceCheck:
    """The check of user_id's snapshot source_id that found status now: an unchanged
    one waits twice as long as the last for the next, up to max_check_days, a changed
    one is due a refresh now, and any other waits as long as the last"""
    now = datetime.now(UTC)
    interval = settings.first_check_days if previous is None else previous.interval_days
    if status == SourceCheckStatus.unchanged:
        interval = min(interval * 2, settings.max_check_days)
    return SourceCheck(
        user_id=user_id,
        source_id=source_id,
        status=status,
        interval_days=interval,
        checked_at=now,
        next_check_at=now
        if status == SourceCheckStatus.changed
        else now + timedelta(days=interval),
        changed_to=changed_to,
    )


class SourceChecker:
    def __init__(
        self,
        engine: AsyncEngine,
        sources: SourcesSettings,
        settings: SourceRefreshSettings,
        transport: httpx.AsyncBaseTransport,
        captions: Captions,
    ) -> None:
        """Checks whether the sources users' notes cite still have the cited text,
        without a model, a sandbox or the wiki"""
        self._engine = engine
        """The harness's database, which holds the ledger and the checks"""

        self._sources = sources
        """Limits on fetching and reading a source"""

        self._settings = settings
        """How often sources are checked"""

        self._transport = transport
        """How sources are fetched"""

        self._captions = captions
        """Where a video's captions come from"""

    async def due(self, user_id: UUID, limit: int) -> list[DueSource]:
        """At most limit of the snapshots user_id's notes cite that are due a check, or
        a refresh run when their status is changed, longest due first"""
        return await list_due_sources(
            self._engine,
            user_id,
            timedelta(days=self._settings.first_check_days),
            datetime.now(UTC),
            limit,
        )

    async def check(
        self, user_id: UUID, source_id: str
    ) -> tuple[SourceCheck, CheckMethod | None] | None:
        """Checks whether the source of user_id's kept snapshot source_id still has its
        text, or for an outdated one the text it was refreshed to, records what it found
        and how it told, none when the source couldn't be read; none when the ledger
        keeps no text of the snapshot"""
        read = await get_kept_source(self._engine, user_id, source_id)
        if read is None:
            return None
        previous = await get_source_check(self._engine, user_id, source_id)
        try:
            fresh = await SourceReader(
                self._engine,
                read.run_id,
                self._sources,
                self._transport,
                self._captions,
                None,
                None,
                None,
                None,
                None,
            ).check(read)
        except SourceUnreadable:
            fresh = None
        check = next_check(
            previous,
            user_id,
            source_id,
            SourceCheckStatus.unreadable
            if fresh is None
            else SourceCheckStatus.unchanged
            if fresh.changed_to is None
            else SourceCheckStatus.outdated
            if previous is not None
            and previous.status == SourceCheckStatus.outdated
            and fresh.changed_to == previous.changed_to
            else SourceCheckStatus.changed,
            None if fresh is None else fresh.changed_to,
            self._settings,
        )
        await create_or_update_source_check(self._engine, check)
        return check, None if fresh is None else fresh.decided_by
