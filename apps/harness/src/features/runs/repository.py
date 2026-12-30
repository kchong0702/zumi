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
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError
from sqlalchemy import (
    Row,
    and_,
    case,
    delete,
    exists,
    false,
    func,
    insert,
    literal_column,
    or_,
    select,
    true,
    update,
)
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
from src.features.runs.constants import (
    ACTIVE_STATUSES,
    MEMORY_AGENT,
    OPEN_STATUSES,
    REFUSED_DECISION_CODES,
)
from src.features.runs.enums import Delivery, RunSignal, RunStatus
from src.features.runs.errors import RunExists, RunLost, RunNotQueued, ThreadBusy
from src.features.runs.schemas import (
    LeasedRun,
    ModelUsage,
    RunRead,
    RunResult,
    ToolUsage,
)
from src.features.runs.selects import COUNTS_AS_LATEST, DECISION_STANDS, page_start
from src.features.threads.enums import MessageRole, ThreadKind
from src.features.threads.models import Message, Thread
from src.infrastructure.event_streams.run_event_stream import RunEventStream
from src.shared.outbox.constants import NEXT_MIDNIGHT
from src.shared.outbox.repository import create_outbox_messages
from src.shared.outbox.schemas import RunStartedPayload, ThreadWakePayload


class Heartbeat(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    lost: frozenset[UUID]
    """The running runs this process no longer owns"""

    cancel_requested: frozenset[UUID]
    """The owner's running runs someone asked to cancel"""


_RUN_READ = (
    models.Run.id,
    models.Run.thread_id,
    models.Run.status,
    models.Run.error_code,
    models.Run.error,
    select(Message.content)
    .where(
        Message.run_id == models.Run.id,
        Message.role == MessageRole.assistant,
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
    Thread.kind,
    Thread.user_id,
    models.Run.client_id,
    models.Run.status,
    models.Run.input,
    models.Run.traceparent,
    models.Run.attempts,
    models.Run.cancel_requested_at.is_not(None).label("cancel_requested"),
)
"""The columns a LeasedRun reads, but started_at and resumable"""


async def create_usage(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    run_id: UUID,
    usage: ModelUsage | ToolUsage,
) -> None:
    """Adds one model or tool call of the user's run, unless an earlier save whose
    answer was lost added it"""
    table = (
        models.RunModelUsage if isinstance(usage, ModelUsage) else models.RunToolUsage
    )
    row = {"user_id": user_id, "run_id": run_id, **usage.model_dump()}
    async with sessions.begin() as session:
        if await session.scalar(select(table.id).filter_by(**row)) is None:
            await session.execute(insert(table).values(row))


async def create_memory_usage(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    usages: dict[UUID, ModelUsage],
) -> set[UUID]:
    """Adds each call made for the user's memories, by its id in Hindsight, that isn't
    there yet, and returns the ids it added"""
    async with sessions.begin() as session:
        await session.execute(
            select(func.pg_advisory_xact_lock(func.hashtext(f"memory {user_id}")))
        )
        added = usages.keys() - set(
            await session.scalars(
                select(models.RunModelUsage.run_id).where(
                    models.RunModelUsage.run_id.in_(usages)
                )
            )
        )
        if added:
            await session.execute(
                insert(models.RunModelUsage),
                [
                    {
                        "user_id": user_id,
                        "run_id": call_id,
                        **usages[call_id].model_dump(),
                    }
                    for call_id in added
                ],
            )
    return added


async def get_last_memory_call(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID
) -> datetime | None:
    """When the latest saved call for the user's memories ended, none before one"""
    async with sessions() as session:
        return await session.scalar(
            select(func.max(models.RunModelUsage.created_at)).where(
                models.RunModelUsage.user_id == user_id,
                models.RunModelUsage.agent == MEMORY_AGENT,
            )
        )


async def get_spend(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    since: datetime,
    currency: str,
) -> Decimal:
    """What the user's model and tool calls since then cost, only those in currency"""
    models_cost, tools_cost = (
        select(func.coalesce(func.sum(usage.cost), 0))
        .where(
            usage.user_id == user_id,
            usage.created_at >= since,
            usage.currency == currency,
        )
        .scalar_subquery()
        for usage in (models.RunModelUsage, models.RunToolUsage)
    )
    async with sessions() as session:
        return (await session.execute(select(models_cost + tools_cost))).scalar_one()


async def get_run_spend(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, currency: str
) -> Decimal:
    """What the run's model and tool calls cost so far, only those in currency"""
    models_cost, tools_cost = (
        select(func.coalesce(func.sum(usage.cost), 0))
        .where(usage.run_id == run_id, usage.currency == currency)
        .scalar_subquery()
        for usage in (models.RunModelUsage, models.RunToolUsage)
    )
    async with sessions() as session:
        return (await session.execute(select(models_cost + tools_cost))).scalar_one()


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
                    DECISION_STANDS,
                    COUNTS_AS_LATEST,
                )
                .order_by(models.Run.created_at.desc())
                .limit(1)
            )
        ).one()
    return RunRead.model_validate(row._asdict())


async def get_paused_at(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID
) -> datetime | None:
    """When the thread's latest run that paused for the user, but a refused decision,
    ended; none when none did"""
    async with sessions() as session:
        return await session.scalar(
            select(func.max(models.Run.finished_at)).where(
                models.Run.thread_id == thread_id,
                models.Run.status == RunStatus.interrupted,
                DECISION_STANDS,
            )
        )


async def list_answers(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID, since: UUID
) -> dict[str, dict[str, JsonValue]]:
    """The user's decisions in the resume of the thread's runs created since the run
    since was, but refused ones, by the interrupt each answers"""
    async with sessions() as session:
        resumes = await session.scalars(
            select(models.Run.input["resume"]).where(
                models.Run.thread_id == thread_id,
                DECISION_STANDS,
                models.Run.created_at
                >= select(models.Run.created_at)
                .where(models.Run.id == since)
                .scalar_subquery(),
            )
        )
        return {
            entry["interruptId"]: entry["payload"]
            for resume in resumes
            for entry in resume or []
        }


async def list_page_runs(
    sessions: async_sessionmaker[AsyncSession],
    thread_id: UUID,
    before: datetime | None,
    limit: int,
) -> list[UUID]:
    """The thread's runs, oldest first, from the first that started anew with one of
    its latest limit messages, written before before when given, until the first that
    started anew after them"""
    starts = select(func.min(models.Run.created_at)).where(
        models.Run.thread_id == thread_id,
        COUNTS_AS_LATEST,
        models.Run.input["resume"][0].is_(None),
    )
    async with sessions() as session:
        return list(
            (
                await session.scalars(
                    select(models.Run.id)
                    .where(
                        models.Run.thread_id == thread_id,
                        COUNTS_AS_LATEST,
                        models.Run.created_at
                        >= starts.where(
                            models.Run.created_at
                            >= page_start(thread_id, before, limit)
                        ).scalar_subquery(),
                        true()
                        if before is None
                        else models.Run.created_at
                        < func.coalesce(
                            starts.where(
                                models.Run.created_at >= before
                            ).scalar_subquery(),
                            literal_column("'infinity'::timestamptz"),
                        ),
                    )
                    .order_by(models.Run.created_at, models.Run.id)
                )
            ).all()
        )


async def get_run_traceparent(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
) -> str | None:
    """The trace of the request that sent the run, none when it wasn't traced"""
    async with sessions() as session:
        return await session.scalar(
            select(models.Run.traceparent).where(models.Run.id == run_id)
        )


async def _lock_thread(session: AsyncSession, thread_id: UUID) -> None:
    """Locks the thread until the transaction ends, against every other transaction
    that locks it"""
    await session.execute(
        select(Thread.id).where(Thread.id == thread_id).with_for_update(key_share=True)
    )


async def _lock_run_thread(session: AsyncSession, run_id: UUID) -> UUID | None:
    """Locks the run's thread as _lock_thread does and returns it, none without the
    run"""
    return await session.scalar(
        select(Thread.id)
        .join(models.Run, models.Run.thread_id == Thread.id)
        .where(models.Run.id == run_id)
        .with_for_update(of=Thread, key_share=True)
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
    run_id = UUID(turn.run_id)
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
                    id=run_id,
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
                    session, thread, approval_expires_after, run_id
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
                    insert(Message).values(
                        id=uuid4(),
                        thread_id=thread,
                        run_id=run_id,
                        role=MessageRole.user,
                        content=user_text,
                    )
                )
            await event_stream.append(session, run_id, agent, started)
            if queued is not None:
                await event_stream.append(session, run_id, agent, queued)
        return status
    except IntegrityError as error:
        async with sessions() as session:
            existing = await session.scalar(
                select(models.Run.thread_id).where(models.Run.id == run_id)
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
) -> list[UUID]:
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
    run_id: UUID,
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
                    run_id=str(row.id),
                    result={"steeredInto": str(run_id)},
                    timestamp=round(time.time() * 1000),
                    metadata={"agent": agent},
                ),
            )
    return [RunAgentInput.model_validate(row.input) for row in steered]


async def update_queued_message(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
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
                        "messages": [
                            UserMessage(id=str(run_id), content=message.content)
                        ]
                    }
                ).model_dump(mode="json", by_alias=True)
            )
        )
        await session.execute(
            update(Message)
            .where(Message.run_id == run_id, Message.role == MessageRole.user)
            .values(content=text)
        )


async def delete_queued_message(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    run_id: UUID,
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
        await session.execute(delete(Message).where(Message.run_id == run_id))
        await event_stream.append(
            session,
            run_id,
            agent,
            RunFinishedEvent(
                thread_id=str(thread_id),
                run_id=str(run_id),
                outcome=RunFinishedCancelledOutcome(),
                timestamp=round(time.time() * 1000),
                metadata={"agent": agent},
            ),
        )


async def update_run_sent_now(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    run_id: UUID,
) -> UUID | None:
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
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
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
    run_id: UUID,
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
                "the run's saved turn can't be read",
                run_id=str(row.id),
                error=str(error),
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
    run_id: UUID,
    owner: str | None,
    agent: str,
    result: RunResult,
    on_end: Callable[[AsyncSession, UUID], Awaitable[None]],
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
            Thread.parent_thread_id,
        )
        .join(Thread, Thread.id == models.Run.thread_id)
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
            and result.error_code not in REFUSED_DECISION_CODES
            and ended.status != RunStatus.queued
        ):
            await create_outbox_messages(
                session,
                [
                    ThreadWakePayload(
                        thread_id=ended.parent_thread_id, run_id=str(run_id)
                    )
                ],
            )
            await event_stream.signal(session, RunSignal.wake, run_id)
        await on_end(session, run_id)
        if result.answer:
            await session.execute(
                insert(Message).values(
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


async def create_wake_tomorrow(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID, run_id: UUID
) -> None:
    """Adds a threads.wake message for the thread, in run_id's trace, due the next
    midnight UTC"""
    async with sessions.begin() as session:
        await create_outbox_messages(
            session,
            [ThreadWakePayload(thread_id=thread_id, run_id=str(run_id))],
            NEXT_MIDNIGHT,
        )


async def get_answer_text(
    sessions: async_sessionmaker[AsyncSession],
    thread_id: UUID,
    run_id: UUID,
    agent: str,
    message_id: str,
) -> str | None:
    """The text of the message message_id that agent sent in the run of the thread, as
    it was last sent, or None when agent sent no such text"""
    async with sessions() as session:
        rows = (
            await session.execute(
                select(models.RunEvent.type, models.RunEvent.event)
                .join(models.Run, models.Run.id == models.RunEvent.run_id)
                .where(
                    models.Run.id == run_id,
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
    run_id: UUID,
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
    sessions: async_sessionmaker[AsyncSession], owner: str, run_ids: Collection[UUID]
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
        .join(Thread, Thread.id == models.Run.thread_id)
        .where(
            Thread.kind.in_(kinds),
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
                .where(models.Run.thread_id == Thread.id, models.Run.id.in_(pending))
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
                .join(Thread, Thread.id == models.Run.thread_id)
                .where(
                    Thread.kind.in_(kinds),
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
        .join(Thread, Thread.id == models.Run.thread_id)
        .where(
            Thread.kind.in_(kinds),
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
                .where(models.Run.thread_id == Thread.id, models.Run.id.in_(stale))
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
                                Thread.kind == ThreadKind.research,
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
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, run_id: UUID
) -> RunRead | None:
    """The run, when it is on one of the user's threads"""
    async with sessions() as session:
        row = (
            await session.execute(
                select(*_RUN_READ)
                .join(Thread, Thread.id == models.Run.thread_id)
                .where(
                    models.Run.id == run_id,
                    Thread.user_id == user_id,
                )
            )
        ).first()
    return None if row is None else RunRead.model_validate(row._asdict())
