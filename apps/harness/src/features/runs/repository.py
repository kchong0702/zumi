import time
from collections.abc import Awaitable, Callable, Collection
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import structlog
from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    EventType,
    RunAgentInput,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunStartedEvent,
    UserMessage,
)
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import (
    Row,
    and_,
    case,
    delete,
    exists,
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
from src.features.approvals.enums import ApprovalStatus
from src.features.approvals.errors import ApprovalNotWaiting
from src.features.approvals.repository import (
    list_latest_approvals,
    list_waiting_approvals,
)
from src.features.runs import models
from src.features.runs.constants import ACTIVE_STATUSES, OPEN_STATUSES
from src.features.runs.enums import (
    Delivery,
    MessageRole,
    RunErrorCode,
    RunSignal,
    RunStatus,
    ThreadKind,
)
from src.features.runs.errors import RunExists, RunLost, RunNotQueued, ThreadBusy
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
from src.features.runs.selects import COUNTS_AS_LATEST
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
    models.Run.traceparent,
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


async def create_usage(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    run_id: str,
    usage: ModelUsage | ToolUsage,
) -> None:
    """Adds one model or tool call of the user's run"""
    async with sessions.begin() as session:
        await session.execute(
            insert(
                models.RunModelUsage
                if isinstance(usage, ModelUsage)
                else models.RunToolUsage
            ).values(user_id=user_id, run_id=run_id, **usage.model_dump())
        )


async def get_spend(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, since: datetime
) -> Decimal:
    """The US dollars the user's model and tool calls cost since since"""
    models_usd, tools_usd = (
        select(func.coalesce(func.sum(usage.usd), 0))
        .where(usage.user_id == user_id, usage.created_at >= since)
        .scalar_subquery()
        for usage in (models.RunModelUsage, models.RunToolUsage)
    )
    async with sessions() as session:
        return (await session.execute(select(models_usd + tools_usd))).scalar_one()


async def get_latest_run(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID
) -> RunRead:
    """The latest run of a thread that has one, but a refused resume or a queued run
    that never started"""
    async with sessions() as session:
        row = (
            await session.execute(
                select(*_RUN_READ)
                .where(
                    models.Run.thread_id == thread_id,
                    models.Run.error_code.is_distinct_from(RunErrorCode.invalid_resume),
                    COUNTS_AS_LATEST,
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


async def get_run_traceparent(
    sessions: async_sessionmaker[AsyncSession], run_id: str
) -> str | None:
    """The trace of the request that sent the run, none when it wasn't traced"""
    async with sessions() as session:
        return await session.scalar(
            select(models.Run.traceparent).where(models.Run.id == run_id)
        )


async def list_deep_research_progress(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID
) -> list[DeepResearchProgress]:
    """The user's research threads whose latest run, but a refused resume or a queued
    run that never started, waits for them, waits to start or is running, newest first,
    each with its latest question, asked by the latest such run with the user's text,
    the progress the runs since sent last and the interrupt a waiting one ended with"""
    latest = (
        select(models.Run.id, models.Run.status)
        .where(
            models.Run.thread_id == models.Thread.id,
            models.Run.error_code.is_distinct_from(RunErrorCode.invalid_resume),
            COUNTS_AS_LATEST,
        )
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
            COUNTS_AS_LATEST,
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
    interrupt_id = (
        select(models.RunEvent.event["outcome"]["interrupts"][0]["id"].astext)
        .where(
            models.RunEvent.run_id == latest.c.id,
            models.RunEvent.type == EventType.RUN_FINISHED,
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


async def _lock_thread(session: AsyncSession, thread_id: UUID) -> None:
    """Locks the thread until the transaction ends, against every other transaction
    that locks it"""
    await session.execute(
        select(models.Thread.id)
        .where(models.Thread.id == thread_id)
        .with_for_update(key_share=True)
    )


async def _lock_run_thread(session: AsyncSession, run_id: str) -> UUID | None:
    """Locks the run's thread as _lock_thread does and returns it, none without the
    run"""
    return await session.scalar(
        select(models.Thread.id)
        .join(models.Run, models.Run.thread_id == models.Thread.id)
        .where(models.Run.id == run_id)
        .with_for_update(of=models.Thread, key_share=True)
    )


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
    queued: CustomEvent | None = None,
    delivery: Delivery = Delivery.queue,
    traceparent: str | None = None,
    approval_expires_after: timedelta | None = None,
) -> RunStatus:
    """Records client_id's turn as a run with status, registering or pending, with its
    first event, its user text, if any, and announced, when given, in the outbox; with
    queued, as queued for delivery behind the thread's active or queued runs, with
    queued as its second event, when the thread has any. With approval_expires_after,
    for an agent whose actions wait for the user that long, a due job or a wake finds a
    thread with a waiting one busy, and an answer goes before the queued runs. Returns
    the status it recorded; raises RunExists for a known run id, ApprovalNotWaiting for
    an answer to an action that doesn't wait and ThreadBusy for a busy thread
    or, without queued, for a turn with user text on a thread it must wait on"""
    props = turn.forwarded_props or {}
    try:
        async with sessions.begin() as session:
            scheduled = props.get("source") == "schedule"
            if queued is not None:
                await _lock_thread(session, thread)
                if not (
                    scheduled
                    and approval_expires_after is not None
                    and await list_waiting_approvals(
                        session, thread, approval_expires_after
                    )
                ) and not await session.scalar(
                    select(
                        exists().where(
                            models.Run.thread_id == thread,
                            models.Run.status.in_(OPEN_STATUSES),
                        )
                    )
                ):
                    queued = None
            elif (
                user_text is not None
                and not turn.resume
                and not props.get("approval")
                and await session.scalar(
                    select(
                        exists().where(
                            models.Run.thread_id == thread,
                            models.Run.status == RunStatus.queued,
                        )
                    )
                )
            ):
                raise ThreadBusy(None, None)
            status = status if queued is None else RunStatus.queued
            await session.execute(
                insert(models.Run).values(
                    id=turn.run_id,
                    thread_id=thread,
                    client_id=client_id,
                    status=status,
                    input=turn.model_dump(mode="json", by_alias=True),
                    delivery=delivery,
                    traceparent=traceparent,
                )
            )
            if (
                queued is None
                and approval_expires_after is not None
                and (turn.resume or scheduled or announced is not None)
            ):
                waiting = await list_waiting_approvals(
                    session, thread, approval_expires_after, turn.run_id
                )
                for answer in turn.resume or []:
                    if answer.interrupt_id not in waiting:
                        raise ApprovalNotWaiting(answer.interrupt_id)
                if waiting and not turn.resume:
                    raise ThreadBusy(None, None)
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
            if queued is not None:
                await event_stream.append(session, turn.run_id, agent, queued)
        return status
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


async def list_queued_runs(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID
) -> list[str]:
    """The ids of the thread's queued runs"""
    async with sessions() as session:
        return list(
            await session.scalars(
                select(models.Run.id).where(
                    models.Run.thread_id == thread_id,
                    models.Run.status == RunStatus.queued,
                )
            )
        )


async def _start_next_queued(
    session: AsyncSession, event_stream: RunEventStream, thread_id: UUID
) -> None:
    """Moves the thread's next queued run, sent now first, then oldest, to pending from
    now, and tells every process it waits"""
    await _lock_thread(session, thread_id)
    started = await session.scalar(
        update(models.Run)
        .where(
            models.Run.id
            == select(models.Run.id)
            .where(
                models.Run.thread_id == thread_id, models.Run.status == RunStatus.queued
            )
            .order_by(
                (models.Run.delivery == Delivery.now).desc(),
                models.Run.created_at,
                models.Run.id,
            )
            .limit(1)
            .with_for_update()
            .scalar_subquery()
        )
        .values(status=RunStatus.pending, created_at=func.now())
        .returning(models.Run.id)
    )
    if started is not None:
        await event_stream.signal(session, RunSignal.pending, started)


async def update_expired_threads(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    expires_after: timedelta,
) -> None:
    """Starts the next queued run of each thread that no run holds and whose last asked
    action expired"""
    async with sessions.begin() as session:
        for thread_id in await session.scalars(
            select(models.Run.thread_id)
            .where(models.Run.status == RunStatus.queued)
            .distinct()
            .order_by(models.Run.thread_id)
        ):
            await _lock_thread(session, thread_id)
            latest = {
                approval.status
                for approval in await list_latest_approvals(
                    session, thread_id, expires_after
                )
            }
            if (
                ApprovalStatus.expired in latest
                and ApprovalStatus.waiting not in latest
                and not await session.scalar(
                    select(
                        exists().where(
                            models.Run.thread_id == thread_id,
                            models.Run.status.in_(ACTIVE_STATUSES),
                        )
                    )
                )
            ):
                await _start_next_queued(session, event_stream, thread_id)


async def update_steered_runs(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    run_id: str,
    agent: str,
) -> list[RunAgentInput]:
    """Ends the queued runs on run_id's thread sent to steer as steered into run_id and
    returns their turns, oldest first"""
    async with sessions.begin() as session:
        rows = (
            await session.execute(
                update(models.Run)
                .where(
                    models.Run.id.in_(
                        select(models.Run.id)
                        .where(
                            models.Run.thread_id
                            == select(models.Run.thread_id)
                            .where(models.Run.id == run_id)
                            .scalar_subquery(),
                            models.Run.status == RunStatus.queued,
                            models.Run.delivery == Delivery.steer,
                        )
                        .with_for_update(skip_locked=True)
                    )
                )
                .values(status=RunStatus.steered, finished_at=func.now())
                .returning(
                    models.Run.id,
                    models.Run.thread_id,
                    models.Run.input,
                    models.Run.created_at,
                )
            )
        ).all()
        steered = sorted(rows, key=lambda row: (row.created_at, row.id))
        for row in steered:
            await event_stream.append(
                session,
                row.id,
                agent,
                RunFinishedEvent(
                    thread_id=str(row.thread_id),
                    run_id=row.id,
                    result={"steeredInto": run_id},
                    timestamp=round(time.time() * 1000),
                    metadata={"agent": agent},
                ),
            )
    return [RunAgentInput.model_validate(row.input) for row in steered]


async def update_queued_message(
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    message: UserMessage,
    text: str,
) -> None:
    """Replaces the queued run's message with message and its transcript text with
    text; raises RunNotQueued once it isn't queued"""
    async with sessions.begin() as session:
        await _lock_run_thread(session, run_id)
        stored = await session.scalar(
            select(models.Run.input)
            .where(models.Run.id == run_id, models.Run.status == RunStatus.queued)
            .with_for_update()
        )
        if stored is None:
            raise RunNotQueued(run_id)
        turn = RunAgentInput.model_validate(stored)
        await session.execute(
            update(models.Run)
            .where(models.Run.id == run_id)
            .values(
                input=turn.model_copy(
                    update={
                        "messages": [UserMessage(id=run_id, content=message.content)]
                    }
                ).model_dump(mode="json", by_alias=True)
            )
        )
        await session.execute(
            update(models.Message)
            .where(
                models.Message.run_id == run_id, models.Message.role == MessageRole.user
            )
            .values(content=text)
        )


async def delete_queued_message(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    run_id: str,
    agent: str,
) -> None:
    """Deletes the queued run's message from the transcript and ends the run of agent
    as cancelled with a RUN_FINISHED; raises RunNotQueued once it isn't queued"""
    async with sessions.begin() as session:
        thread_id = await session.scalar(
            update(models.Run)
            .where(models.Run.id == run_id, models.Run.status == RunStatus.queued)
            .values(status=RunStatus.cancelled, finished_at=func.now())
            .returning(models.Run.thread_id)
        )
        if thread_id is None:
            raise RunNotQueued(run_id)
        await session.execute(
            delete(models.Message).where(models.Message.run_id == run_id)
        )
        await event_stream.append(
            session,
            run_id,
            agent,
            RunFinishedEvent(
                thread_id=str(thread_id),
                run_id=run_id,
                outcome=RunFinishedCancelledOutcome(),
                timestamp=round(time.time() * 1000),
                metadata={"agent": agent},
            ),
        )


async def update_run_sent_now(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    run_id: str,
) -> str | None:
    """Marks the queued run sent now and returns its thread's active run, or starts it
    when there is none; raises RunNotQueued once it isn't queued"""
    async with sessions.begin() as session:
        thread_id = await _lock_run_thread(session, run_id)
        if (
            await session.scalar(
                update(models.Run)
                .where(models.Run.id == run_id, models.Run.status == RunStatus.queued)
                .values(delivery=Delivery.now)
                .returning(models.Run.id)
            )
            is None
        ):
            raise RunNotQueued(run_id)
        active = await session.scalar(
            select(models.Run.id).where(
                models.Run.thread_id == thread_id,
                models.Run.status.in_(ACTIVE_STATUSES),
            )
        )
        if active is None:
            await _start_next_queued(session, event_stream, thread_id)
        return active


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
        traceparent=row.traceparent,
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
    """Ends the run in one transaction with its terminal event and answer, what on_end
    does with the session and the run's id, and, when its thread has a parent thread and
    LangGraph didn't refuse its resume and it held its thread, a wake of the parent,
    which it tells every process of: only while owner holds the run and it is running,
    or, with no owner, while it is registering, pending or queued. A run that held its
    thread and didn't stop to wait for the user moves the thread's next queued run, sent
    now first, then oldest, to pending. Returns the run as it was before it ended, or
    None when it ended none"""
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
            ended.status
            not in (RunStatus.registering, RunStatus.pending, RunStatus.queued)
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
            and ended.status != RunStatus.queued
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
        await event_stream.append(session, run_id, agent, result.event)
        if ended.status != RunStatus.queued and result.status != RunStatus.interrupted:
            await _start_next_queued(session, event_stream, ended.thread_id)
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
            and_(
                models.Message.role == MessageRole.user,
                models.Run.input["forwardedProps"][
                    "source"
                ].astext.is_not_distinct_from("schedule"),
            ).label("scheduled"),
            models.Message.created_at,
        )
        .join(models.Run, models.Run.id == models.Message.run_id)
        .where(models.Message.thread_id == thread_id)
        .order_by(models.Message.created_at.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(models.Message.created_at < before)
    async with sessions() as session:
        rows = (await session.execute(query)).all()
    return [MessageRead.model_validate(row._asdict()) for row in reversed(rows)]
