from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.sources.repository import (
    create_refresh,
    delete_outdated_citation,
    delete_source_check,
    delete_uncited_reads,
    delete_unread_source,
    delete_unused_snapshot,
    list_unread_sources,
    list_unused_snapshots,
    lock_due_outdated_citation,
    lock_due_source_check,
    update_outdated_citation,
    update_source_check,
)
from src.infrastructure.sources import ResearchSourceChecker


async def check_sources(
    sessions: async_sessionmaker[AsyncSession], checker: ResearchSourceChecker
) -> bool:
    """Checks each due source no other process holds, one transaction each, and says
    whether none failed; one that failed is due again after its gap"""
    worked = True
    async with sessions() as session:
        while True:
            async with session.begin():
                due = await lock_due_source_check(session)
                if due is None:
                    return worked
                try:
                    async with session.begin_nested():
                        has_text = await checker.check(session, due)
                except Exception:
                    structlog.stdlib.get_logger().exception(
                        "checking a source failed", source_id=str(due.source_id)
                    )
                    worked = False
                    has_text = True
                if has_text:
                    await update_source_check(session, due)
                else:
                    await delete_source_check(session, due.source_id)


async def retry_refreshes(
    sessions: async_sessionmaker[AsyncSession], max_retries: int
) -> bool:
    """Sends a refresh again for each due outdated citation no other process holds, one
    transaction each, deleting one tried max_retries times or no longer outdated;
    whether none failed"""
    worked = True
    async with sessions() as session:
        while True:
            async with session.begin():
                due = await lock_due_outdated_citation(session)
                if due is None:
                    return worked
                try:
                    async with session.begin_nested():
                        sent = due.attempts < max_retries and await create_refresh(
                            session, due.user_id, due.source_id
                        )
                except Exception:
                    structlog.stdlib.get_logger().exception(
                        "sending a refresh again failed",
                        user_id=str(due.user_id),
                        source_id=str(due.source_id),
                    )
                    worked = False
                    await update_outdated_citation(session, due)
                    continue
                if sent:
                    due.attempts += 1
                    await update_outdated_citation(session, due)
                else:
                    await delete_outdated_citation(session, due.user_id, due.source_id)


async def _delete_each[Id: (UUID, str)](
    sessions: async_sessionmaker[AsyncSession],
    list_ids: Callable[[AsyncSession], Awaitable[list[Id]]],
    delete: Callable[[AsyncSession, Id], Awaitable[None]],
) -> bool:
    """Deletes each row list_ids finds, one transaction each, and says whether none
    failed"""
    worked = True
    async with sessions() as session:
        found = await list_ids(session)
    for row_id in found:
        try:
            async with sessions.begin() as session:
                await delete(session, row_id)
        except Exception:
            structlog.stdlib.get_logger().exception(
                "deleting what nothing points to failed", id=str(row_id)
            )
            worked = False
    return worked


async def delete_unused_sources(
    sessions: async_sessionmaker[AsyncSession], keep: timedelta
) -> bool:
    """Deletes the uncited reads of runs that ended more than keep ago, then the sources
    and snapshots nothing points to, and says whether none failed"""
    async with sessions.begin() as session:
        await delete_uncited_reads(session, keep)
    sources = await _delete_each(sessions, list_unread_sources, delete_unread_source)
    snapshots = await _delete_each(
        sessions, list_unused_snapshots, delete_unused_snapshot
    )
    return sources and snapshots
