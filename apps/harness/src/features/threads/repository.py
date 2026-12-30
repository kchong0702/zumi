from datetime import datetime
from uuid import UUID

from ag_ui.core import EventType
from sqlalchemy import and_, func, select, true
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.runs.enums import RunErrorCode, RunStatus
from src.features.runs.models import Run, RunEvent
from src.features.runs.repository import _COUNTS_AS_LATEST
from src.features.threads import models
from src.features.threads.enums import MessageRole, ThreadKind
from src.features.threads.schemas import DeepResearchProgress, MessageRead, ThreadRead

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


async def list_deep_research_progress(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID
) -> list[DeepResearchProgress]:
    """The user's research threads whose latest run, but a refused resume or a queued
    run that never started, waits for them, waits to start or is running, newest first,
    each with its latest question, asked by the latest such run with the user's text,
    the progress the runs since sent last and the interrupt a waiting one ended with"""
    latest = (
        select(Run.id, Run.status)
        .where(
            Run.thread_id == models.Thread.id,
            Run.error_code.is_distinct_from(RunErrorCode.invalid_resume),
            _COUNTS_AS_LATEST,
        )
        .order_by(Run.created_at.desc())
        .limit(1)
        .lateral()
    )
    asked = (
        select(models.Message.content, Run.created_at)
        .select_from(models.Message)
        .join(Run, Run.id == models.Message.run_id)
        .where(
            models.Message.thread_id == models.Thread.id,
            models.Message.role == MessageRole.user,
            _COUNTS_AS_LATEST,
        )
        .order_by(models.Message.created_at.desc())
        .limit(1)
        .lateral()
    )
    progress = (
        select(RunEvent.event["value"])
        .select_from(RunEvent)
        .join(Run, Run.id == RunEvent.run_id)
        .where(
            Run.thread_id == models.Thread.id,
            Run.created_at >= asked.c.created_at,
            RunEvent.type == EventType.CUSTOM,
            RunEvent.event["name"].astext == "deep_research_progress",
        )
        .order_by(RunEvent.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    interrupt_id = (
        select(RunEvent.event["outcome"]["interrupts"][0]["id"].astext)
        .where(
            RunEvent.run_id == latest.c.id,
            RunEvent.type == EventType.RUN_FINISHED,
        )
        .scalar_subquery()
    )
    async with sessions() as session:
        rows = (
            await session.execute(
                select(
                    models.Thread.id,
                    latest.c.id.label("run_id"),
                    latest.c.status,
                    asked.c.content.label("question"),
                    func.extract("epoch", func.now() - asked.c.created_at).label(
                        "elapsed_s"
                    ),
                    progress.label("progress"),
                    interrupt_id.label("interrupt_id"),
                )
                .select_from(models.Thread)
                .join(latest, true())
                .join(asked, true())
                .where(
                    models.Thread.user_id == user_id,
                    models.Thread.kind == ThreadKind.research,
                    latest.c.status.in_(
                        [
                            RunStatus.registering,
                            RunStatus.pending,
                            RunStatus.running,
                            RunStatus.interrupted,
                        ]
                    ),
                )
                .order_by(models.Thread.created_at.desc())
            )
        ).all()
    return [
        DeepResearchProgress(
            thread_id=row.id,
            run_id=row.run_id,
            status="awaiting_approval"
            if row.status == RunStatus.interrupted
            else row.status,
            question=row.question,
            elapsed_s=float(row.elapsed_s),
            steps=None if row.progress is None else row.progress["steps"],
            round=None if row.progress is None else row.progress["round"],
            max_rounds=None if row.progress is None else row.progress["maxRounds"],
            note=None if row.progress is None else row.progress["note"],
            interrupt_id=row.interrupt_id,
        )
        for row in rows
    ]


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
            and_(
                models.Message.role == MessageRole.user,
                Run.input["forwardedProps"]["source"].astext.is_not_distinct_from(
                    "schedule"
                ),
            ).label("scheduled"),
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
