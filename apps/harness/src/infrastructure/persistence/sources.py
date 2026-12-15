from collections.abc import Collection

from sqlalchemy import Select, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence.enums import SourceKind
from src.infrastructure.persistence.tables import runs, source_reads, threads
from src.infrastructure.persistence.types import SourceRead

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


def _fetched_by_user(run_id: str) -> Select:
    """A query for the latest snapshot run_id's user fetched in any run"""
    run = runs.alias("run")
    thread = threads.alias("thread")
    return (
        select(*_SOURCE_READ)
        .join(runs, runs.c.id == source_reads.c.run_id)
        .join(threads, threads.c.id == runs.c.thread_id)
        .where(
            threads.c.user_id
            == select(thread.c.user_id)
            .join(run, run.c.thread_id == thread.c.id)
            .where(run.c.id == run_id)
            .scalar_subquery(),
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
                _fetched_by_user(run_id).where(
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
                _fetched_by_user(run_id).where(
                    source_reads.c.source_id == image_id,
                    source_reads.c.kind == SourceKind.image,
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_user_latest_read(
    engine: AsyncEngine, run_id: str, canonical_url: str
) -> SourceRead | None:
    """The latest fetch of canonical_url by run_id's user that read text, whether the
    ledger still keeps it or not"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _fetched_by_user(run_id).where(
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
    """Drops the text of the snapshots the research call scope_id read that cited
    leaves out, keeping the rest of each record"""
    async with engine.begin() as connection:
        await connection.execute(
            update(source_reads)
            .where(
                source_reads.c.scope_id == scope_id,
                source_reads.c.source_id.is_not(None),
                source_reads.c.source_id.not_in(cited),
                source_reads.c.text.is_not(None),
            )
            .values(text=None)
        )
