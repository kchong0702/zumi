from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, select, true
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.runs.models import Run
from src.features.threads import models
from src.features.threads.enums import MessageRole, ThreadKind
from src.features.threads.schemas import MessageRead, ThreadRead
from src.features.threads.selects import message_text

_THREAD_READ = (
    models.Thread.id,
    models.Thread.user_id,
    models.Thread.kind,
    models.Thread.subject,
    models.Thread.created_at,
)
"""The columns a ThreadRead reads"""


async def get_or_create_thread(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    kind: ThreadKind,
    subject: str | None,
    parent_thread_id: UUID | None = None,
    thread_id: UUID | None = None,
) -> ThreadRead:
    """The user's general, note or background thread, made on first use; for a
    research thread, the one with thread_id, made on first use, or else a new one,
    started from parent_thread_id when given"""
    async with sessions.begin() as session:
        thread = (
            await session.execute(
                upsert(models.Thread)
                .values(
                    id=thread_id or func.gen_random_uuid(),
                    user_id=user_id,
                    kind=kind,
                    subject=subject,
                    parent_thread_id=parent_thread_id,
                )
                .on_conflict_do_nothing()
                .returning(*_THREAD_READ)
            )
        ).first() or (
            await session.execute(
                select(*_THREAD_READ).where(
                    models.Thread.user_id == user_id,
                    models.Thread.kind == kind,
                    models.Thread.subject.is_not_distinct_from(subject),
                    true() if thread_id is None else models.Thread.id == thread_id,
                )
            )
        ).one()
    return ThreadRead.model_validate(thread._asdict())


async def get_thread(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, thread_id: UUID
) -> ThreadRead | None:
    """The thread, when it is the user's"""
    async with sessions() as session:
        thread = (
            await session.execute(
                select(*_THREAD_READ).where(
                    models.Thread.id == thread_id,
                    models.Thread.user_id == user_id,
                )
            )
        ).first()
    return None if thread is None else ThreadRead.model_validate(thread._asdict())


async def get_thread_user(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID
) -> UUID:
    """The user the thread belongs to"""
    async with sessions() as session:
        return await session.scalar(
            select(models.Thread.user_id).where(models.Thread.id == thread_id)
        )


async def get_thread_by_id(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID
) -> ThreadRead | None:
    """The thread, whoever's it is, none once it is gone"""
    async with sessions() as session:
        thread = (
            await session.execute(
                select(*_THREAD_READ).where(models.Thread.id == thread_id)
            )
        ).first()
    return None if thread is None else ThreadRead.model_validate(thread._asdict())


async def list_research_thread_ids(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID
) -> list[UUID]:
    """The user's research threads, newest first"""
    async with sessions() as session:
        return list(
            await session.scalars(
                select(models.Thread.id)
                .where(
                    models.Thread.user_id == user_id,
                    models.Thread.kind == ThreadKind.research,
                )
                .order_by(models.Thread.created_at.desc())
            )
        )


async def get_research_question(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID, run_id: UUID
) -> tuple[str, float] | None:
    """The thread's latest message from the user written no later than the run, and
    how many seconds ago; none when there is none"""
    async with sessions() as session:
        row = (
            await session.execute(
                select(
                    message_text(models.Message.content).label("content"),
                    func.extract("epoch", func.now() - models.Message.created_at).label(
                        "elapsed_s"
                    ),
                )
                .where(
                    models.Message.thread_id == thread_id,
                    models.Message.role == MessageRole.user,
                    models.Message.created_at
                    <= select(Run.created_at).where(Run.id == run_id).scalar_subquery(),
                )
                .order_by(models.Message.created_at.desc())
                .limit(1)
            )
        ).first()
    return None if row is None else (row.content, float(row.elapsed_s))


async def list_threads(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    kind: ThreadKind | None,
    subject: str | None,
    limit: int,
    offset: int,
) -> list[ThreadRead]:
    """A page of the user's threads, newest first: limit of them after skipping offset,
    only of kind and on subject when given"""
    query = (
        select(*_THREAD_READ)
        .where(models.Thread.user_id == user_id)
        .order_by(models.Thread.created_at.desc(), models.Thread.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if kind is not None:
        query = query.where(models.Thread.kind == kind)
    if subject is not None:
        query = query.where(models.Thread.subject == subject)
    async with sessions() as session:
        rows = (await session.execute(query)).all()
    return [ThreadRead.model_validate(row._asdict()) for row in rows]


async def list_thread_messages(
    sessions: async_sessionmaker[AsyncSession],
    thread_id: UUID,
    before: datetime | None,
    limit: int,
) -> list[MessageRead]:
    """The latest limit messages of the thread, written before before when given,
    oldest first"""
    query = (
        select(
            models.Message.id,
            models.Message.run_id,
            models.Message.role,
            models.Message.content,
            and_(models.Message.role == MessageRole.user, Run.scheduled).label(
                "scheduled"
            ),
            models.Message.created_at,
        )
        .join(Run, Run.id == models.Message.run_id)
        .where(models.Message.thread_id == thread_id)
        .order_by(models.Message.created_at.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(models.Message.created_at < before)
    async with sessions() as session:
        rows = (await session.execute(query)).all()
    return [MessageRead.model_validate(row._asdict()) for row in reversed(rows)]
