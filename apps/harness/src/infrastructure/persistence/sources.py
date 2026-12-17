from collections.abc import Collection
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, Select, func, insert, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence.enums import (
    SourceCheckStatus,
    SourceKind,
    ThreadKind,
)
from src.infrastructure.persistence.tables import (
    run_model_usage,
    runs,
    source_checks,
    source_reads,
    threads,
)
from src.infrastructure.persistence.types import DueSource, SourceCheck, SourceRead

_SOURCE_READ = [column for column in source_reads.c if column.name != "id"]
"""The columns of a SourceRead"""


async def create_source_read(engine: AsyncEngine, read: SourceRead) -> None:
    """Records that a run read a source, without the NUL characters Postgres can't
    keep in text"""
    async with engine.begin() as connection:
        await connection.execute(
            insert(source_reads).values(
                {
                    name: value.replace("\x00", "") if isinstance(value, str) else value
                    for name, value in read.model_dump().items()
                }
            )
        )


async def get_scope_source(
    engine: AsyncEngine, scope_id: str, canonical_url: str
) -> SourceRead | None:
    """The latest snapshot of canonical_url that the research call scope_id fetched and
    whose text the ledger still keeps"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                select(*_SOURCE_READ)
                .where(
                    source_reads.c.scope_id == scope_id,
                    source_reads.c.text.is_not(None),
                    source_reads.c.source_id.is_not(None),
                    source_reads.c.canonical_url == canonical_url,
                    source_reads.c.reused.is_(False),
                )
                .order_by(source_reads.c.id.desc())
                .limit(1)
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


def _run_user(run_id: str) -> ColumnElement[UUID]:
    """The user whose thread run_id is on"""
    run = runs.alias("run")
    thread = threads.alias("thread")
    return (
        select(thread.c.user_id)
        .join(run, run.c.thread_id == thread.c.id)
        .where(run.c.id == run_id)
        .scalar_subquery()
    )


def _fetched_by(user: UUID | ColumnElement[UUID]) -> Select:
    """A query for the latest snapshot user fetched in any run"""
    return (
        select(*_SOURCE_READ)
        .join(runs, runs.c.id == source_reads.c.run_id)
        .join(threads, threads.c.id == runs.c.thread_id)
        .where(
            threads.c.user_id == user,
            source_reads.c.source_id.is_not(None),
            source_reads.c.reused.is_(False),
        )
        .order_by(source_reads.c.fetched_at.desc(), source_reads.c.id.desc())
        .limit(1)
    )


async def get_user_source(
    engine: AsyncEngine, run_id: str, source_id: str
) -> SourceRead | None:
    """The latest fetch of the snapshot source_id by run_id's user whose text the
    ledger still keeps"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _fetched_by(_run_user(run_id)).where(
                    source_reads.c.source_id == source_id,
                    source_reads.c.text.is_not(None),
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_kept_source(
    engine: AsyncEngine, user_id: UUID, source_id: str
) -> SourceRead | None:
    """The latest fetch of the snapshot source_id by user_id whose text the ledger
    still keeps"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _fetched_by(user_id).where(
                    source_reads.c.source_id == source_id,
                    source_reads.c.text.is_not(None),
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_user_image(
    engine: AsyncEngine, run_id: str, image_id: str
) -> SourceRead | None:
    """The latest save of the image image_id by run_id's user"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _fetched_by(_run_user(run_id)).where(
                    source_reads.c.source_id == image_id,
                    source_reads.c.kind == SourceKind.image,
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_run_user_id(engine: AsyncEngine, run_id: str) -> UUID | None:
    """The user whose thread run_id is on"""
    async with engine.connect() as connection:
        return (await connection.execute(select(_run_user(run_id)))).scalar()


async def get_user_latest_read(
    engine: AsyncEngine, run_id: str, canonical_url: str
) -> SourceRead | None:
    """The latest fetch of canonical_url by run_id's user that read text, whether the
    ledger still keeps it or not"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _fetched_by(_run_user(run_id)).where(
                    source_reads.c.canonical_url == canonical_url
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def list_scope_hashes(
    engine: AsyncEngine, scope_id: str, source_id: str
) -> set[str]:
    """The full hashes of the snapshots with source_id that the research call scope_id
    read"""
    async with engine.connect() as connection:
        found = await connection.execute(
            select(source_reads.c.sha256).where(
                source_reads.c.scope_id == scope_id,
                source_reads.c.source_id == source_id,
            )
        )
    return set(found.scalars())


async def list_scope_sources(engine: AsyncEngine, scope_id: str) -> list[SourceRead]:
    """The snapshots the research call scope_id read whose text the ledger still
    keeps"""
    async with engine.connect() as connection:
        found = await connection.execute(
            select(*_SOURCE_READ)
            .where(
                source_reads.c.scope_id == scope_id,
                source_reads.c.text.is_not(None),
                source_reads.c.source_id.is_not(None),
            )
            .order_by(source_reads.c.id)
        )
    return [SourceRead.model_validate(row._asdict()) for row in found]


async def update_uncited_sources(
    engine: AsyncEngine, scope_id: str, cited: Collection[str]
) -> None:
    """Drops the text and page notes of the snapshots the research call scope_id read
    that cited leaves out, keeping the rest of each record"""
    async with engine.begin() as connection:
        await connection.execute(
            update(source_reads)
            .where(
                source_reads.c.scope_id == scope_id,
                source_reads.c.source_id.is_not(None),
                source_reads.c.source_id.not_in(cited),
                source_reads.c.text.is_not(None),
            )
            .values(text=None, pages=[])
        )


async def get_source_check(
    engine: AsyncEngine, user_id: UUID, source_id: str
) -> SourceCheck | None:
    """The last check of the snapshot source_id that user_id's notes cite"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                select(source_checks).where(
                    source_checks.c.user_id == user_id,
                    source_checks.c.source_id == source_id,
                )
            )
        ).first()
    return None if found is None else SourceCheck.model_validate(found._asdict())


async def create_or_update_source_check(
    engine: AsyncEngine, check: SourceCheck
) -> None:
    """Records check as the last check of its user's snapshot"""
    async with engine.begin() as connection:
        values = check.model_dump()
        await connection.execute(
            upsert(source_checks)
            .values(values)
            .on_conflict_do_update(
                index_elements=[source_checks.c.user_id, source_checks.c.source_id],
                set_=values,
            )
        )


async def list_due_sources(
    engine: AsyncEngine,
    user_id: UUID,
    first_check: timedelta,
    now: datetime,
    limit: int,
) -> list[DueSource]:
    """The snapshots user_id's notes cite, by the ledger's kept text, that are due a
    check or a refresh by now, longest due first; one never checked is due
    first_check after its latest fetch"""
    latest = (
        select(
            source_reads.c.source_id,
            source_reads.c.url,
            source_reads.c.fetched_at,
        )
        .ext(distinct_on(source_reads.c.source_id))
        .join(runs, runs.c.id == source_reads.c.run_id)
        .join(threads, threads.c.id == runs.c.thread_id)
        .where(
            threads.c.user_id == user_id,
            source_reads.c.source_id.is_not(None),
            source_reads.c.text.is_not(None),
            source_reads.c.reused.is_(False),
        )
        .order_by(
            source_reads.c.source_id,
            source_reads.c.fetched_at.desc(),
            source_reads.c.id.desc(),
        )
        .subquery()
    )
    due_at = func.coalesce(
        source_checks.c.next_check_at, latest.c.fetched_at + first_check
    )
    async with engine.connect() as connection:
        found = await connection.execute(
            select(
                latest.c.source_id,
                latest.c.url,
                source_checks.c.status,
                due_at.label("due_at"),
            )
            .outerjoin(
                source_checks,
                (source_checks.c.user_id == user_id)
                & (source_checks.c.source_id == latest.c.source_id),
            )
            .where(
                due_at <= now,
                source_checks.c.status.is_distinct_from(SourceCheckStatus.refreshed),
            )
            .order_by(due_at, latest.c.source_id)
            .limit(limit)
        )
    return [DueSource.model_validate(row._asdict()) for row in found]


async def count_refresh_tokens(
    engine: AsyncEngine, run_id: str, since: datetime
) -> int:
    """The tokens the runs on run_id's user's source refresh thread wrote and read
    since since"""
    async with engine.connect() as connection:
        return (
            await connection.execute(
                select(
                    func.coalesce(
                        func.sum(
                            run_model_usage.c.input_tokens
                            + run_model_usage.c.output_tokens
                        ),
                        0,
                    )
                )
                .join(runs, runs.c.id == run_model_usage.c.run_id)
                .join(threads, threads.c.id == runs.c.thread_id)
                .where(
                    threads.c.user_id == _run_user(run_id),
                    threads.c.kind == ThreadKind.source_refresh,
                    runs.c.created_at >= since,
                )
            )
        ).scalar_one()
