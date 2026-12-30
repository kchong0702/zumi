from datetime import timedelta
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import SourceRefreshSettings, SourcesSettings
from src.features.sources.domain import record_check
from src.features.sources.models import ResearchSourceCheck
from src.features.sources.repository import (
    create_research_source_checks,
    create_source_version,
    get_source_to_check,
)
from src.infrastructure.sources.errors import SourceUnreadable
from src.infrastructure.sources.reader import Captions, SourceReader
from src.infrastructure.sources.urls import pinned


async def record_cited_sources(
    first_check_days: int, session: AsyncSession, run_id: UUID
) -> None:
    """Has each source run_id cited that may change checked first_check_days from
    now, in session's transaction"""
    await create_research_source_checks(
        session, run_id, timedelta(days=first_check_days), pinned
    )


class SourceService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        sources: SourcesSettings,
        settings: SourceRefreshSettings,
        transport: httpx.AsyncBaseTransport,
        captions: Captions,
    ) -> None:
        """Holds the sessions, the limits on reading a source, how often sources are
        checked, and how sources and videos' captions are fetched"""
        self._sessions = sessions
        self._sources = sources
        self._settings = settings
        self._transport = transport
        self._captions = captions

    async def check(self, session: AsyncSession, last: ResearchSourceCheck) -> bool:
        """Checks last's source again, adding a version and a refresh for each user citing
        an older one when its text changed, and puts what it found in last; whether it has text"""
        source = await get_source_to_check(session, last.source_id)
        if source is None:
            return False
        try:
            fresh = await SourceReader(
                self._sessions,
                None,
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
                last.etag if last.snapshot_id == source.snapshot_id else None,
                last.last_modified if last.snapshot_id == source.snapshot_id else None,
            )
        except SourceUnreadable:
            fresh = None
        if (
            fresh is not None
            and fresh.changed_to is not None
            and not await create_source_version(
                session, last.source_id, fresh.changed_to
            )
        ):
            fresh = None
        record_check(last, source.snapshot_id, fresh, self._settings.max_check_days)
        return True
