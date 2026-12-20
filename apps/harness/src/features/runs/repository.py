from collections.abc import Awaitable, Callable, Collection
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import structlog
from ag_ui.core import BaseEvent, EventType, RunAgentInput, RunStartedEvent
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import (
    Row,
    and_,
    case,
    false,
    func,
    insert,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.actor import SYSTEM_ACTOR
from src.features.runs import models
from src.features.runs.constants import ACTIVE_STATUSES
from src.features.runs.enums import (
    MessageRole,
    RunErrorCode,
    RunSignal,
    RunStatus,
    ThreadKind,
)
from src.features.runs.errors import RunExists, RunLost, ThreadBusy
from src.features.runs.schemas import (
    DeepResearchProgress,
    LeasedRun,
    MessageRead,
    ModelUsage,
    RunRead,
    RunResult,
    ThreadRead,
    ToolUsage,
)
from src.infrastructure.event_streams.run_event_stream import RunEventStream
from src.shared.outbox.repository import create_outbox_messages
from src.shared.outbox.schemas import RunStartedPayload, WakePayload


class Heartbeat(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    lost: frozenset[str]
    """The running runs this process no longer owns"""

    cancel_requested: frozenset[str]
    """The owner's running runs someone asked to cancel"""


_THREAD_READ = (
    models.Thread.id,
    models.Thread.user_id,
    models.Thread.kind,
    models.Thread.subject,
    models.Thread.created_at,
)
"""The columns a ThreadRead reads"""

_RUN_READ = (
    models.Run.id,
    models.Run.thread_id,
    models.Run.status,
    models.Run.error_code,
    models.Run.error,
    select(models.Message.content)
    .where(
        models.Message.run_id == models.Run.id,
        models.Message.role == MessageRole.assistant,
    )
    .scalar_subquery()
    .label("answer"),
    models.Run.created_at,
    models.Run.first_token_at,
    models.Run.finished_at,
)
"""The columns a RunRead reads"""

_LEASED_RUN = (
    models.Run.id,
    models.Thread.kind,
    models.Thread.user_id,
    models.Run.client_id,
    models.Run.status,
    models.Run.input,
    models.Run.attempts,
    models.Run.cancel_requested_at.is_not(None).label("cancel_requested"),
)
"""The columns a LeasedRun reads, but started_at and resumable"""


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


async def list_model_usage(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, since: datetime
) -> list[ModelUsage]:
    """The tokens each agent of the user's runs that ended since since spent on each
    model"""
    async with sessions() as session:
        found = await session.execute(
            select(
                models.RunModelUsage.agent,
                models.RunModelUsage.provider,
                models.RunModelUsage.model,
                models.RunModelUsage.input_tokens,
                models.RunModelUsage.output_tokens,
                models.RunModelUsage.reasoning_tokens,
                models.RunModelUsage.cached_input_tokens,
                models.RunModelUsage.cache_write_input_tokens,
            ).where(
                models.RunModelUsage.user_id == user_id,
                models.RunModelUsage.created_at >= since,
            )
        )
    return [ModelUsage.model_validate(row._asdict()) for row in found]


async def list_tool_usage(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, since: datetime
) -> list[ToolUsage]:
    """The calls each agent of the user's runs that ended since since made to each tool,
    leaving out calls no provider answered"""
    async with sessions() as session:
        found = await session.execute(
            select(
                models.RunToolUsage.agent,
                models.RunToolUsage.tool,
                models.RunToolUsage.provider,
                models.RunToolUsage.calls,
                models.RunToolUsage.failures,
                models.RunToolUsage.duration_ms,
            ).where(
                models.RunToolUsage.user_id == user_id,
                models.RunToolUsage.created_at >= since,
                models.RunToolUsage.provider.is_not(None),
            )
        )
    return [ToolUsage.model_validate(row._asdict()) for row in found]


async def get_latest_run(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID
) -> RunRead:
    """The latest run of a thread that has one, but a refused resume"""
    async with sessions() as session:
        row = (
            await session.execute(
                select(*_RUN_READ)
                .where(
                    models.Run.thread_id == thread_id,
                    models.Run.error_code.is_distinct_from(RunErrorCode.invalid_resume),
                )
                .order_by(models.Run.created_at.desc())
                .limit(1)
            )
        ).one()
    return RunRead.model_validate(row._asdict())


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
    """The user's research threads whose latest run waits for them, waits to start or is
    running, newest first, each with its latest question, asked by the latest run with
    the user's text, and the progress the runs since sent last"""
    latest = (
        select(models.Run.id, models.Run.status)
        .where(models.Run.thread_id == models.Thread.id)
        .order_by(models.Run.created_at.desc())
        .limit(1)
        .lateral()
    )
    asked = (
        select(models.Message.content, models.Run.created_at)
        .select_from(models.Message)
        .join(models.Run, models.Run.id == models.Message.run_id)
        .where(
            models.Message.thread_id == models.Thread.id,
            models.Message.role == MessageRole.user,
        )
        .order_by(models.Message.created_at.desc())
        .limit(1)
        .lateral()
    )
    progress = (
        select(models.RunEvent.event["value"])
        .select_from(models.RunEvent)
        .join(models.Run, models.Run.id == models.RunEvent.run_id)
        .where(
            models.Run.thread_id == models.Thread.id,
            models.Run.created_at >= asked.c.created_at,
            models.RunEvent.type == EventType.CUSTOM,
            models.RunEvent.event["name"].astext == "deep_research_progress",
        )
        .order_by(models.RunEvent.id.desc())
        .limit(1)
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
            steps=None if row.progress is None else len(row.progress["steps"]),
            steps_done=None
            if row.progress is None
            else sum(step["status"] != "open" for step in row.progress["steps"]),
            round=None if row.progress is None else row.progress["round"],
            max_rounds=None if row.progress is None else row.progress["maxRounds"],
            note=None if row.progress is None else row.progress["note"],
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


async def create_run(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    thread: UUID,
    client_id: str,
    turn: RunAgentInput,
    user_text: str | None,
    status: RunStatus,
    agent: str,
    started: RunStartedEvent,
    announced: RunStartedPayload | None = None,
) -> None:
    """Records client_id's turn as a run with status, registering or pending, with its
    first event, its user text, if any, and announced, when given, in the outbox;
    raises RunExists for a known run id and ThreadBusy for a busy thread"""
    try:
        async with sessions.begin() as session:
            await session.execute(
                insert(models.Run).values(
                    id=turn.run_id,
                    thread_id=thread,
                    client_id=client_id,
                    status=status,
                    input=turn.model_dump(mode="json", by_alias=True),
                )
            )
            if announced is not None:
                await create_outbox_messages(session, [announced])
            if user_text is not None:
                await session.execute(
                    insert(models.Message).values(
                        id=uuid4(),
                        thread_id=thread,
                        run_id=turn.run_id,
                        role=MessageRole.user,
                        content=user_text,
                    )
                )
            await event_stream.append(session, turn.run_id, agent, started)
    except IntegrityError as error:
        async with sessions() as session:
            existing = await session.scalar(
                select(models.Run.thread_id).where(models.Run.id == turn.run_id)
            )
            if existing is not None:
                raise RunExists(existing) from error
            if error.orig.diag.constraint_name != "ix_runs_running_thread_id":
                raise
            running = (
                await session.execute(
                    select(models.Run.id, models.Run.client_id).where(
                        models.Run.thread_id == thread,
                        models.Run.status.in_(ACTIVE_STATUSES),
                    )
                )
            ).first()
            raise ThreadBusy(
                None if running is None else running.id,
                None if running is None else running.client_id,
            ) from error


async def update_run_registered(
    sessions: async_sessionmaker[AsyncSession], run_id: str
) -> bool:
    """Moves the run from registering to pending; whether it was still registering"""
    async with sessions.begin() as session:
        return (
            await session.scalar(
                update(models.Run)
                .where(
                    models.Run.id == run_id, models.Run.status == RunStatus.registering
                )
                .values(status=RunStatus.pending)
                .returning(models.Run.id)
            )
            is not None
        )


async def create_run_event(
    session: AsyncSession,
    event_stream: RunEventStream,
    run_id: str,
    owner: str,
    agent: str,
    event: BaseEvent,
) -> int:
    """Appends the event to the run's events in a transaction of its own and returns
    its id; raises RunLost unless owner holds the run and it is running"""
    async with session.begin():
        held = await session.scalar(
            select(models.Run.id)
            .where(
                models.Run.id == run_id,
                models.Run.owner == owner,
                models.Run.status == RunStatus.running,
            )
            .with_for_update(read=True)
        )
        if held is None:
            raise RunLost(run_id)
        return await event_stream.append(session, run_id, agent, event)


def _leased_run(row: Row, leased: bool) -> LeasedRun:
    """The run in row, with no turn when the saved one can't be read, logging why when
    a process leased the run"""
    try:
        turn = RunAgentInput.model_validate(row.input)
    except ValidationError as error:
        if leased:
            structlog.stdlib.get_logger().error(
                "the run's saved turn can't be read", run_id=row.id, error=str(error)
            )
        turn = None

    return LeasedRun(
        id=row.id,
        kind=row.kind,
        user_id=row.user_id,
        client_id=row.client_id,
        status=row.status,
        input=turn,
        started_at=row.started_at,
        attempts=row.attempts,
        resumable=row.resumable,
        cancel_requested=row.cancel_requested,
    )


async def update_run_end(
    session: AsyncSession,
    event_stream: RunEventStream,
    run_id: str,
    owner: str | None,
    agent: str,
    result: RunResult,
    on_end: Callable[[AsyncSession, str], Awaitable[None]],
) -> LeasedRun | None:
    """Ends the run in one transaction with its terminal event, answer and usage, what
    on_end does with the session and the run's id, and, when its thread has a parent
    thread and LangGraph didn't refuse its resume, a wake of the parent, which it tells
    every process of: only while owner holds the run and it is running, or, with no
    owner, while it is registering or pending.
    Returns the run as it was before it ended, or None when it ended none"""
    run = (
        select(
            *_LEASED_RUN,
            models.Run.started_at,
            false().label("resumable"),
            models.Run.thread_id,
            models.Thread.parent_thread_id,
        )
        .join(models.Thread, models.Thread.id == models.Run.thread_id)
        .where(models.Run.id == run_id)
    )
    async with session.begin():
        ended = (
            await session.execute(
                (
                    run if owner is None else run.where(models.Run.owner == owner)
                ).with_for_update(of=models.Run)
            )
        ).first()
        if ended is None or (
            ended.status not in (RunStatus.registering, RunStatus.pending)
            if owner is None
            else ended.status != RunStatus.running
        ):
            return None
        await session.execute(
            update(models.Run)
            .where(models.Run.id == run_id)
            .values(
                status=result.status,
                error_code=result.error_code,
                error=result.error,
                first_token_at=result.first_token_at,
                finished_at=result.finished_at,
            )
        )
        if (
            ended.parent_thread_id is not None
            and result.error_code != RunErrorCode.invalid_resume
        ):
            await create_outbox_messages(
                session, [WakePayload(thread_id=ended.parent_thread_id, run_id=run_id)]
            )
            await event_stream.signal(session, RunSignal.wake, run_id)
        await on_end(session, run_id)
        if result.answer:
            await session.execute(
                insert(models.Message).values(
                    id=uuid4(),
                    thread_id=ended.thread_id,
                    run_id=run_id,
                    role=MessageRole.assistant,
                    content=result.answer,
                )
            )
        if result.model_usage:
            await session.execute(
                insert(models.RunModelUsage),
                [
                    {"user_id": ended.user_id, "run_id": run_id, **usage.model_dump()}
                    for usage in result.model_usage
                ],
            )
        if result.tool_usage:
            await session.execute(
                insert(models.RunToolUsage),
                [
                    {"user_id": ended.user_id, "run_id": run_id, **usage.model_dump()}
                    for usage in result.tool_usage
                ],
            )
        await event_stream.append(session, run_id, agent, result.event)
        return _leased_run(ended, leased=False)


async def get_answer_text(
    sessions: async_sessionmaker[AsyncSession],
    thread_id: UUID,
    agent: str,
    message_id: str,
) -> str | None:
    """The text of the message message_id that agent sent in a run of the thread, as
    it was last sent, or None when agent sent no such text"""
    async with sessions() as session:
        rows = (
            await session.execute(
                select(models.RunEvent.type, models.RunEvent.event)
                .join(models.Run, models.Run.id == models.RunEvent.run_id)
                .where(
                    models.Run.thread_id == thread_id,
                    models.RunEvent.agent == agent,
                    models.RunEvent.type.in_(
                        (
                            EventType.TEXT_MESSAGE_START.value,
                            EventType.TEXT_MESSAGE_CONTENT.value,
                        )
                    ),
                    models.RunEvent.event["messageId"].astext == message_id,
                )
                .order_by(models.RunEvent.id)
            )
        ).all()
    text = ""
    for type_, event in rows:
        text = (
            "" if type_ == EventType.TEXT_MESSAGE_START.value else text + event["delta"]
        )
    return text or None


async def update_cancel_requested(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    run_id: str,
) -> bool:
    """Marks the running run as asked to be cancelled and signals its owner; whether
    it was still running"""
    async with sessions.begin() as session:
        requested = await session.scalar(
            update(models.Run)
            .where(models.Run.id == run_id, models.Run.status == RunStatus.running)
            .values(cancel_requested_at=func.now())
            .returning(models.Run.id)
        )
        if requested is None:
            return False
        await event_stream.signal(session, RunSignal.cancel, run_id)
        return True


async def update_heartbeats(
    sessions: async_sessionmaker[AsyncSession], owner: str, run_ids: Collection[str]
) -> Heartbeat:
    """Marks owner's runs among run_ids alive, and says which of run_ids are running
    without owner and which of them someone asked to cancel"""
    running = models.Run.status == RunStatus.running
    async with sessions.begin() as session:
        await session.execute(
            update(models.Run)
            .where(models.Run.id.in_(run_ids), models.Run.owner == owner, running)
            .values(heartbeat_at=func.now())
        )
        rows = (
            await session.execute(
                select(
                    models.Run.id,
                    and_(running, models.Run.owner.is_distinct_from(owner)).label(
                        "lost"
                    ),
                    and_(running, models.Run.cancel_requested_at.is_not(None)).label(
                        "cancel_requested"
                    ),
                ).where(models.Run.id.in_(run_ids))
            )
        ).all()
    return Heartbeat(
        lost=frozenset(row.id for row in rows if row.lost),
        cancel_requested=frozenset(
            row.id for row in rows if row.cancel_requested and not row.lost
        ),
    )


async def lease_pending(
    sessions: async_sessionmaker[AsyncSession],
    owner: str,
    kinds: Collection[ThreadKind],
    pending_timeout_s: float,
    limit: int,
) -> list[LeasedRun]:
    """Makes owner the owner of up to limit of the oldest pending runs on threads of
    kinds that have waited less than pending_timeout_s, as running, locking each so
    only one of two racing processes gets it"""
    pending = (
        select(models.Run.id)
        .join(models.Thread, models.Thread.id == models.Run.thread_id)
        .where(
            models.Thread.kind.in_(kinds),
            models.Run.status == RunStatus.pending,
            models.Run.created_at >= func.now() - timedelta(seconds=pending_timeout_s),
        )
        .order_by(models.Run.created_at, models.Run.id)
        .limit(limit)
        .with_for_update(of=models.Run, skip_locked=True)
    )
    async with sessions.begin() as session:
        rows = (
            await session.execute(
                update(models.Run)
                .where(
                    models.Run.thread_id == models.Thread.id, models.Run.id.in_(pending)
                )
                .values(
                    status=RunStatus.running,
                    started_at=func.now(),
                    owner=owner,
                    heartbeat_at=func.now(),
                    updated_by=SYSTEM_ACTOR,
                )
                .returning(
                    *_LEASED_RUN, models.Run.started_at, true().label("resumable")
                )
            )
        ).all()
        return [_leased_run(row, leased=True) for row in rows]


async def list_expired_runs(
    sessions: async_sessionmaker[AsyncSession],
    kinds: Collection[ThreadKind],
    status: RunStatus,
    timeout_s: float,
) -> list[RunRead]:
    """The runs on threads of kinds still in status timeout_s or longer after they
    were created"""
    async with sessions() as session:
        rows = (
            await session.execute(
                select(*_RUN_READ)
                .join(models.Thread, models.Thread.id == models.Run.thread_id)
                .where(
                    models.Thread.kind.in_(kinds),
                    models.Run.status == status,
                    models.Run.created_at < func.now() - timedelta(seconds=timeout_s),
                )
            )
        ).all()
    return [RunRead.model_validate(row._asdict()) for row in rows]


async def lease_stale(
    sessions: async_sessionmaker[AsyncSession],
    owner: str,
    kinds: Collection[ThreadKind],
    dead_after_s: float,
    resume_within_s: float,
    deep_research_resume_within_s: float,
    limit: int,
) -> list[LeasedRun]:
    """Makes owner the owner of up to limit running runs on threads of kinds with no
    owner or one that hasn't marked them alive for dead_after_s, locking each so only
    one of two racing processes gets it; one resumes when it started within
    resume_within_s, or deep_research_resume_within_s on a research thread"""
    started_at = func.coalesce(models.Run.started_at, models.Run.created_at)
    stale = (
        select(models.Run.id)
        .join(models.Thread, models.Thread.id == models.Run.thread_id)
        .where(
            models.Thread.kind.in_(kinds),
            models.Run.status == RunStatus.running,
            or_(
                models.Run.heartbeat_at.is_(None),
                models.Run.heartbeat_at < func.now() - timedelta(seconds=dead_after_s),
            ),
        )
        .limit(limit)
        .with_for_update(of=models.Run, skip_locked=True)
    )
    async with sessions.begin() as session:
        rows = (
            await session.execute(
                update(models.Run)
                .where(
                    models.Run.thread_id == models.Thread.id, models.Run.id.in_(stale)
                )
                .values(
                    owner=owner,
                    heartbeat_at=func.now(),
                    attempts=models.Run.attempts + 1,
                )
                .returning(
                    *_LEASED_RUN,
                    started_at.label("started_at"),
                    (
                        started_at
                        >= func.now()
                        - case(
                            (
                                models.Thread.kind == ThreadKind.research,
                                timedelta(seconds=deep_research_resume_within_s),
                            ),
                            else_=timedelta(seconds=resume_within_s),
                        )
                    ).label("resumable"),
                )
            )
        ).all()
        return [_leased_run(row, leased=True) for row in rows]


async def release(sessions: async_sessionmaker[AsyncSession], owner: str) -> None:
    """Gives up owner's runs, so the next sweep of any process takes them over"""
    async with sessions.begin() as session:
        await session.execute(
            update(models.Run)
            .where(models.Run.owner == owner, models.Run.status == RunStatus.running)
            .values(owner=None, heartbeat_at=None)
        )


async def get_run(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, run_id: str
) -> RunRead | None:
    """The run, when it is on one of the user's threads"""
    async with sessions() as session:
        row = (
            await session.execute(
                select(*_RUN_READ)
                .join(models.Thread, models.Thread.id == models.Run.thread_id)
                .where(
                    models.Run.id == run_id,
                    models.Thread.user_id == user_id,
                )
            )
        ).first()
    return None if row is None else RunRead.model_validate(row._asdict())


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
            models.Message.created_at,
        )
        .where(models.Message.thread_id == thread_id)
        .order_by(models.Message.created_at.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(models.Message.created_at < before)
    async with sessions() as session:
        rows = (await session.execute(query)).all()
    return [MessageRead.model_validate(row._asdict()) for row in reversed(rows)]
