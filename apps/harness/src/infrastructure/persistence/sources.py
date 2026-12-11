from collections.abc import Collection

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence.tables import source_reads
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
    """The latest snapshot of canonical_url that the research call scope_id read and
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
                )
                .order_by(source_reads.c.id.desc())
                .limit(1)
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
