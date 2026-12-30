from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from ag_ui.core import RunFinishedCancelledOutcome, RunFinishedEvent
from agent_runtime import RunRead as RuntimeRunRead
from agent_runtime import RunStatus
from sqlalchemy import (
    delete,
    exists,
    func,
    insert,
    literal_column,
    select,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.actor import current_actor
from src.features.runs import models
from src.features.runs.constants import MEMORY_AGENT, WAKE_CLIENT
from src.features.runs.enums import RunSignal
from src.features.runs.schemas import ModelUsage, RunInputWrite, RunRead, ToolUsage
from src.features.runs.selects import page_start
from src.features.threads.enums import MessageRole
from src.features.threads.models import Message, Thread
from src.shared.outbox.constants import NEXT_MIDNIGHT
from src.shared.outbox.repository import create_outbox_messages
from src.shared.outbox.schemas import RunStartedPayload, ThreadWakePayload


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


def _status(run: RuntimeRunRead) -> RunStatus:
    """The run's status, cancelled for a run that succeeded with RUN_FINISHED's
    cancelled outcome, such as a discarded research plan"""
    if (
        run.status == RunStatus.success
        and run.result is not None
        and isinstance(
            RunFinishedEvent.model_validate_json(run.result).outcome,
            RunFinishedCancelledOutcome,
        )
    ):
        return RunStatus.cancelled
    return run.status


async def list_runs(
    sessions: async_sessionmaker[AsyncSession],
    runs: Sequence[RuntimeRunRead],
    user_id: UUID | None = None,
) -> list[RunRead]:
    """The runs, as the runtime has them, with their answers and times kept here; a
    run kept nowhere here, or with user_id not the user's, is left out"""
    query = (
        select(
            models.Run.id,
            models.Run.first_token_at,
            models.Run.finished_at,
            select(Message.content)
            .where(
                Message.run_id == models.Run.id,
                Message.role == MessageRole.assistant,
            )
            .scalar_subquery()
            .label("answer"),
        )
        .join(Thread, Thread.id == models.Run.thread_id)
        .where(models.Run.id.in_([run.run_id for run in runs]))
    )
    if user_id is not None:
        query = query.where(Thread.user_id == user_id)
    async with sessions() as session:
        rows = {row.id: row for row in await session.execute(query)}
    return [
        RunRead(
            id=run.run_id,
            thread_id=run.thread_id,
            status=_status(run),
            error_code=run.error_code,
            error=run.error,
            answer=rows[run.run_id].answer,
            first_token_at=rows[run.run_id].first_token_at,
            finished_at=rows[run.run_id].finished_at,
            created_at=run.created_at,
        )
        for run in runs
        if run.run_id in rows
    ]


async def get_run_thread(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, run_id: UUID
) -> UUID | None:
    """The thread of the run, when it is one of the user's"""
    async with sessions() as session:
        return await session.scalar(
            select(models.Run.thread_id)
            .join(Thread, Thread.id == models.Run.thread_id)
            .where(models.Run.id == run_id, Thread.user_id == user_id)
        )


async def list_page_runs(
    sessions: async_sessionmaker[AsyncSession],
    thread_id: UUID,
    before: datetime | None,
    limit: int,
) -> list[UUID]:
    """The thread's runs, oldest first, from the first with a user message among its
    latest limit messages, written before before when given, until the next run with a
    user message after them"""
    asked = exists().where(
        Message.run_id == models.Run.id, Message.role == MessageRole.user
    )
    starts = select(func.min(models.Run.created_at)).where(
        models.Run.thread_id == thread_id, asked
    )
    async with sessions() as session:
        return list(
            await session.scalars(
                select(models.Run.id)
                .where(
                    models.Run.thread_id == thread_id,
                    models.Run.created_at
                    >= starts.where(
                        models.Run.created_at >= page_start(thread_id, before, limit)
                    ).scalar_subquery(),
                    true()
                    if before is None
                    else models.Run.created_at
                    < func.coalesce(
                        starts.where(models.Run.created_at >= before).scalar_subquery(),
                        literal_column("'infinity'::timestamptz"),
                    ),
                )
                .order_by(models.Run.created_at, models.Run.id)
            )
        )


async def create_or_update_run(
    sessions: async_sessionmaker[AsyncSession], run: RunInputWrite
) -> None:
    """Adds the run and its user's message, or sets the message to the run's text, with
    a wake run's start in the outbox when it adds the run; a deleted message stays
    deleted"""
    run_id = UUID(run.turn.run_id)
    thread_id = UUID(run.turn.thread_id)
    async with sessions.begin() as session:
        added = await session.scalar(
            upsert(models.Run)
            .values(id=run_id, thread_id=thread_id, client_id=run.client_id)
            .on_conflict_do_nothing()
            .returning(models.Run.id)
        )
        if added is not None and run.client_id == WAKE_CLIENT:
            await create_outbox_messages(
                session, [RunStartedPayload(run_id=str(run_id), user_id=run.user_id)]
            )
        if run.user_text is None or run.deleted:
            return
        message = upsert(Message).values(
            id=run_id,
            thread_id=thread_id,
            run_id=run_id,
            role=MessageRole.user,
            content=run.user_text,
        )
        await session.execute(
            message.on_conflict_do_update(
                index_elements=[Message.id],
                set_={
                    "content": message.excluded.content,
                    "updated_at": func.now(),
                    "updated_by": current_actor(),
                },
            )
        )


async def update_queued_message(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, text: str
) -> None:
    """Sets the text of the queued run's user message"""
    async with sessions.begin() as session:
        await session.execute(
            update(Message)
            .where(Message.run_id == run_id, Message.role == MessageRole.user)
            .values(content=text)
        )


async def delete_run_message(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
) -> None:
    """Deletes the run's user message from the transcript"""
    async with sessions.begin() as session:
        await session.execute(
            delete(Message).where(
                Message.run_id == run_id, Message.role == MessageRole.user
            )
        )


async def update_run_answer(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    first_token_at: datetime | None,
    answer: str,
) -> None:
    """Sets when the run first streamed text, and adds its answer unless it has one"""
    async with sessions.begin() as session:
        thread_id = await session.scalar(
            update(models.Run)
            .where(models.Run.id == run_id)
            .values(
                first_token_at=func.coalesce(models.Run.first_token_at, first_token_at)
            )
            .returning(models.Run.thread_id)
        )
        if not answer or await session.scalar(
            select(
                exists().where(
                    Message.run_id == run_id, Message.role == MessageRole.assistant
                )
            )
        ):
            return
        await session.execute(
            insert(Message).values(
                id=func.gen_random_uuid(),
                thread_id=thread_id,
                run_id=run_id,
                role=MessageRole.assistant,
                content=answer,
            )
        )


async def update_run_end(
    session: AsyncSession, run: RuntimeRunRead, wakes: bool, deleted: bool
) -> bool:
    """Marks the run's end handled at the time it ended, once, with a wake of its
    thread's parent thread when wakes and the user's message gone when deleted"""
    ended = (
        await session.execute(
            update(models.Run)
            .where(
                models.Run.id == run.run_id,
                models.Run.finished_at.is_(None),
                Thread.id == models.Run.thread_id,
            )
            .values(finished_at=run.ended_at)
            .returning(Thread.parent_thread_id)
        )
    ).first()
    if ended is None:
        return False
    if wakes and ended.parent_thread_id is not None:
        await create_outbox_messages(
            session,
            [
                ThreadWakePayload(
                    thread_id=ended.parent_thread_id, run_id=str(run.run_id)
                )
            ],
        )
        await session.execute(
            select(
                func.pg_notify(
                    func.concat(func.current_schema(), f".{RunSignal.wake}"),
                    str(run.run_id),
                )
            )
        )
    if deleted:
        await session.execute(
            delete(Message).where(
                Message.run_id == run.run_id, Message.role == MessageRole.user
            )
        )
    return True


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
