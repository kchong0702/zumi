from datetime import timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.infrastructure.persistence.enums import JobKind
from src.infrastructure.persistence.tables import scheduled_jobs
from src.infrastructure.persistence.types import ScheduledJob


async def create_scheduled_job(
    engine: AsyncEngine, kind: JobKind, subject: str, every: timedelta
) -> None:
    """Adds the job of kind about subject, due now and every every after, unless it
    is there"""
    async with engine.begin() as connection:
        await connection.execute(
            upsert(scheduled_jobs)
            .values(kind=kind, subject=subject, next_run_at=func.now(), every=every)
            .on_conflict_do_nothing()
        )


async def claim_due_job(connection: AsyncConnection) -> ScheduledJob | None:
    """Locks the longest due job no other process holds for the connection's
    transaction, none when no job is due"""
    found = (
        await connection.execute(
            select(
                scheduled_jobs.c.kind,
                scheduled_jobs.c.subject,
                scheduled_jobs.c.every,
                scheduled_jobs.c.state,
            )
            .where(scheduled_jobs.c.next_run_at <= func.now())
            .order_by(scheduled_jobs.c.next_run_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
    ).first()
    return None if found is None else ScheduledJob.model_validate(found._asdict())


async def update_scheduled_job(connection: AsyncConnection, job: ScheduledJob) -> None:
    """Records that job ran now with its state and gap, due again that gap from now"""
    await connection.execute(
        update(scheduled_jobs)
        .where(
            scheduled_jobs.c.kind == job.kind, scheduled_jobs.c.subject == job.subject
        )
        .values(
            state=job.state,
            every=job.every,
            last_run_at=func.now(),
            next_run_at=func.now() + job.every,
        )
    )


async def delete_scheduled_job(connection: AsyncConnection, job: ScheduledJob) -> None:
    """Deletes job"""
    await connection.execute(
        delete(scheduled_jobs).where(
            scheduled_jobs.c.kind == job.kind, scheduled_jobs.c.subject == job.subject
        )
    )
