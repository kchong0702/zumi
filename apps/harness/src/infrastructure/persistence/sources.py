from collections.abc import Collection

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence.tables import source_reads
from src.infrastructure.persistence.types import SourceRead

_SOURCE_READ = [column for column in source_reads.c if column.name != "id"]
"""The columns of a SourceRead"""


async def create_source_read(engine: AsyncEngine, read: SourceRead) -> None:
    """Records that a run read a source"""
    async with engine.begin() as connection:
        await connection.execute(insert(source_reads).values(read.model_dump()))


async def get_run_source(
    engine: AsyncEngine,
    run_id: str,
    tool_call_ids: Collection[str],
    canonical_url: str,
) -> SourceRead | None:
    """The latest snapshot of canonical_url that the run's tool_call_ids read and whose
    text the ledger still keeps"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                select(*_SOURCE_READ)
                .where(
                    source_reads.c.run_id == run_id,
                    source_reads.c.text.is_not(None),
                    source_reads.c.source_id.is_not(None),
                    source_reads.c.tool_call_id.in_(tool_call_ids),
                    source_reads.c.canonical_url == canonical_url,
                )
                .order_by(source_reads.c.id.desc())
                .limit(1)
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def update_uncited_sources(
    engine: AsyncEngine,
    run_id: str,
    tool_call_ids: Collection[str],
    cited: Collection[str],
) -> set[str]:
    """Drops the text of the snapshots the run's tool_call_ids read that cited leaves
    out, keeping the rest of each record, and returns their ids"""
    async with engine.begin() as connection:
        dropped = await connection.execute(
            update(source_reads)
            .where(
                source_reads.c.run_id == run_id,
                source_reads.c.tool_call_id.in_(tool_call_ids),
                source_reads.c.source_id.is_not(None),
                source_reads.c.source_id.not_in(cited),
                source_reads.c.text.is_not(None),
            )
            .values(text=None)
            .returning(source_reads.c.source_id)
        )
        return {source_id for (source_id,) in dropped}
