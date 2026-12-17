from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence.enums import (
    SourceCheckStatus,
    SourceKind,
    ThreadKind,
)
from src.infrastructure.persistence.tables import (
    research_reads,
    research_snapshots,
    run_model_usage,
    runs,
    source_checks,
    threads,
)
from src.infrastructure.persistence.types import (
    DueSource,
    PageNote,
    SourceCheck,
    SourceRead,
)

_SOURCE_READ = [
    research_reads.c.run_id,
    research_reads.c.snapshot_id,
    research_snapshots.c.hash,
    research_snapshots.c.kind,
    research_reads.c.url,
    research_reads.c.normalized_url,
    research_reads.c.fetched_url,
    research_reads.c.http_status,
    research_reads.c.found_by,
    research_snapshots.c.title,
    research_snapshots.c.author,
    research_snapshots.c.licence,
    research_snapshots.c.doi,
    research_snapshots.c.text,
    research_snapshots.c.page_notes,
    research_snapshots.c.ocr_lines,
    research_snapshots.c.file_id,
    research_reads.c.read_at,
]
"""The columns of a SourceRead"""


def _reads() -> Select:
    """A query for reads with their snapshots"""
    return select(*_SOURCE_READ).join(
        research_snapshots, research_snapshots.c.id == research_reads.c.snapshot_id
    )


def _kept() -> ColumnElement[bool]:
    """Whether a read's snapshot is a source's text, not a search result's or an
    image"""
    return research_snapshots.c.text.is_not(None) & (
        research_snapshots.c.kind != SourceKind.snippet
    )


async def create_source_read(engine: AsyncEngine, read: SourceRead) -> bool:
    """Records that a run read a snapshot, storing the snapshot once, without the NUL
    characters Postgres can't keep in text, and filling in page notes it lacked;
    false, recording nothing, when another text holds the snapshot's id"""
    values = {
        name: value.replace("\x00", "") if isinstance(value, str) else value
        for name, value in read.model_dump().items()
    }
    snapshot = {"id": read.snapshot_id} | {
        name: value for name, value in values.items() if name in research_snapshots.c
    }
    async with engine.begin() as connection:
        stored = upsert(research_snapshots).values(snapshot)
        await connection.execute(
            stored.on_conflict_do_update(
                index_elements=[research_snapshots.c.id],
                set_={"page_notes": stored.excluded.page_notes},
                where=research_snapshots.c.hash == stored.excluded.hash,
            )
        )
        held = await connection.scalar(
            select(research_snapshots.c.hash).where(
                research_snapshots.c.id == snapshot["id"]
            )
        )
        if held != snapshot["hash"]:
            return False
        await connection.execute(
            upsert(research_reads)
            .values(
                {
                    name: value
                    for name, value in values.items()
                    if name in research_reads.c
                }
            )
            .on_conflict_do_nothing()
        )
    return True


async def get_run_read(
    engine: AsyncEngine, run_id: str, normalized_url: str
) -> SourceRead | None:
    """The latest snapshot of normalized_url that run_id read"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _reads()
                .where(
                    research_reads.c.run_id == run_id,
                    research_reads.c.normalized_url == normalized_url,
                    _kept(),
                )
                .order_by(research_reads.c.id.desc())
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


def _read_by(user: UUID | ColumnElement[UUID]) -> Select:
    """A query for the latest snapshot user read in any run"""
    return (
        _reads()
        .join(runs, runs.c.id == research_reads.c.run_id)
        .join(threads, threads.c.id == runs.c.thread_id)
        .where(
            threads.c.user_id == user,
            research_snapshots.c.kind != SourceKind.snippet,
        )
        .order_by(research_reads.c.read_at.desc(), research_reads.c.id.desc())
        .limit(1)
    )


async def get_snapshot_notes(
    engine: AsyncEngine, snapshot_id: str, hash: str
) -> tuple[PageNote, ...]:
    """The page notes of the snapshot snapshot_id, when its text has hash"""
    async with engine.connect() as connection:
        notes = await connection.scalar(
            select(research_snapshots.c.page_notes).where(
                research_snapshots.c.id == snapshot_id,
                research_snapshots.c.hash == hash,
            )
        )
    return tuple(PageNote.model_validate(note) for note in notes or ())


async def get_user_source(
    engine: AsyncEngine, run_id: str, snapshot_id: str
) -> SourceRead | None:
    """run_id's user's latest read of the source snapshot snapshot_id"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _read_by(_run_user(run_id)).where(
                    research_reads.c.snapshot_id == snapshot_id, _kept()
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_kept_source(
    engine: AsyncEngine, user_id: UUID, snapshot_id: str
) -> SourceRead | None:
    """user_id's latest read of the source snapshot snapshot_id"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _read_by(user_id).where(
                    research_reads.c.snapshot_id == snapshot_id, _kept()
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
                _read_by(_run_user(run_id)).where(
                    research_reads.c.snapshot_id == image_id,
                    research_snapshots.c.kind == SourceKind.image,
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_run_user_id(engine: AsyncEngine, run_id: str) -> UUID | None:
    """The user whose thread run_id is on"""
    async with engine.connect() as connection:
        return (await connection.execute(select(_run_user(run_id)))).scalar()


async def get_user_latest_read(
    engine: AsyncEngine, run_id: str, normalized_url: str
) -> SourceRead | None:
    """run_id's user's latest read of normalized_url that wasn't a search result"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _read_by(_run_user(run_id)).where(
                    research_reads.c.normalized_url == normalized_url
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def list_run_sources(engine: AsyncEngine, run_id: str) -> list[SourceRead]:
    """The sources run_id read, oldest first, without search results and images"""
    async with engine.connect() as connection:
        found = await connection.execute(
            _reads()
            .where(research_reads.c.run_id == run_id, _kept())
            .order_by(research_reads.c.id)
        )
    return [SourceRead.model_validate(row._asdict()) for row in found]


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
    """The snapshots user_id's runs cited that are due a check or a refresh by now,
    longest due first; one never checked is due first_check after its latest read"""
    latest = (
        select(
            research_reads.c.snapshot_id,
            research_reads.c.url,
            research_reads.c.read_at,
        )
        .ext(distinct_on(research_reads.c.snapshot_id))
        .join(runs, runs.c.id == research_reads.c.run_id)
        .join(threads, threads.c.id == runs.c.thread_id)
        .where(threads.c.user_id == user_id, research_reads.c.cited)
        .order_by(
            research_reads.c.snapshot_id,
            research_reads.c.read_at.desc(),
            research_reads.c.id.desc(),
        )
        .subquery()
    )
    due_at = func.coalesce(
        source_checks.c.next_check_at, latest.c.read_at + first_check
    )
    async with engine.connect() as connection:
        found = await connection.execute(
            select(
                latest.c.snapshot_id.label("source_id"),
                latest.c.url,
                source_checks.c.status,
                due_at.label("due_at"),
            )
            .outerjoin(
                source_checks,
                (source_checks.c.user_id == user_id)
                & (source_checks.c.source_id == latest.c.snapshot_id),
            )
            .where(
                due_at <= now,
                source_checks.c.status.is_distinct_from(SourceCheckStatus.refreshed),
            )
            .order_by(due_at, latest.c.snapshot_id)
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
