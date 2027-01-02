from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import ColumnElement, Date, case, cast, func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from src.features.runs.constants import MEMORY_AGENT
from src.features.runs.models import Run, RunModelUsage, RunToolUsage
from src.features.threads.enums import MessageRole, ThreadKind
from src.features.threads.models import Message, Thread
from src.features.threads.selects import message_text


def _day(usage: type[RunModelUsage | RunToolUsage]) -> ColumnElement[date]:
    """The UTC day usage was recorded"""
    return cast(func.timezone("UTC", usage.created_at), Date)


def _used(
    usage: type[RunModelUsage | RunToolUsage],
    user_id: UUID,
    since: datetime,
    currency: str,
) -> ColumnElement[bool]:
    """Whether usage is a call of user_id's in currency that ended at since or later"""
    return (
        (usage.user_id == user_id)
        & (usage.created_at >= since)
        & (usage.currency == currency)
    )


async def list_days(
    session: AsyncSession, user_id: UUID, since: datetime, currency: str
) -> Sequence[tuple[date, int, Decimal]]:
    """The runs of user_id's that called a model or a tool and what the calls, those
    for their memories included, cost, by UTC day"""
    calls = union_all(
        *(
            select(
                _day(usage).label("day"),
                case((usage.agent != MEMORY_AGENT, usage.run_id)).label("run_id"),
                usage.cost,
            ).where(_used(usage, user_id, since, currency))
            for usage in (RunModelUsage, RunToolUsage)
        )
    ).subquery()
    found = await session.execute(
        select(
            calls.c.day, func.count(calls.c.run_id.distinct()), func.sum(calls.c.cost)
        ).group_by(calls.c.day)
    )
    return found.all()


async def list_models(
    session: AsyncSession, user_id: UUID, since: datetime, currency: str
) -> Sequence[tuple[str, str | None, int, Decimal]]:
    """The input and output tokens of user_id's model calls and what they cost, by agent
    and model, most expensive first"""
    tokens = func.sum(RunModelUsage.input_tokens + RunModelUsage.output_tokens)
    cost = func.sum(RunModelUsage.cost)
    found = await session.execute(
        select(RunModelUsage.agent, RunModelUsage.model, tokens, cost)
        .where(_used(RunModelUsage, user_id, since, currency))
        .group_by(RunModelUsage.agent, RunModelUsage.model)
        .order_by(cost.desc(), tokens.desc())
    )
    return found.all()


async def list_tools(
    session: AsyncSession, user_id: UUID, since: datetime, currency: str
) -> Sequence[tuple[str, str | None, int, int, Decimal]]:
    """How many tool calls user_id's runs made, how many failed and what they cost, by
    tool and provider, most expensive first"""
    calls = func.count()
    cost = func.sum(RunToolUsage.cost)
    found = await session.execute(
        select(
            RunToolUsage.tool,
            RunToolUsage.provider,
            calls,
            calls.filter(RunToolUsage.failed),
            cost,
        )
        .where(_used(RunToolUsage, user_id, since, currency))
        .group_by(RunToolUsage.tool, RunToolUsage.provider)
        .order_by(cost.desc(), calls.desc())
    )
    return found.all()


async def list_top_runs(
    session: AsyncSession, user_id: UUID, since: datetime, currency: str, limit: int
) -> Sequence[tuple[UUID, UUID, ThreadKind, str | None, datetime, int, Decimal]]:
    """The limit most expensive of user_id's ended runs that still exist: each one's id,
    thread, its thread's kind, the user's text, when it ended, its tokens and cost"""
    calls = union_all(
        select(
            RunModelUsage.run_id,
            (RunModelUsage.input_tokens + RunModelUsage.output_tokens).label("tokens"),
            RunModelUsage.cost,
        ).where(_used(RunModelUsage, user_id, since, currency)),
        select(RunToolUsage.run_id, literal(0), RunToolUsage.cost).where(
            _used(RunToolUsage, user_id, since, currency)
        ),
    ).subquery()
    tokens = func.sum(calls.c.tokens)
    cost = func.sum(calls.c.cost)
    found = await session.execute(
        select(
            Run.id,
            Run.thread_id,
            Thread.kind,
            select(message_text(Message.content))
            .where(Message.run_id == Run.id, Message.role == MessageRole.user)
            .order_by(Message.created_at)
            .limit(1)
            .scalar_subquery(),
            Run.finished_at,
            tokens,
            cost,
        )
        .join(Run, Run.id == calls.c.run_id)
        .join(Thread, Thread.id == Run.thread_id)
        .where(Run.finished_at.is_not(None))
        .group_by(Run.id, Thread.id)
        .order_by(cost.desc(), tokens.desc())
        .limit(limit)
    )
    return found.all()
