from datetime import UTC, datetime, time
from decimal import Decimal
from uuid import UUID

import structlog
from babel.numbers import format_currency
from langchain_core.messages.ai import UsageMetadata
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import SpendSettings
from src.features.runs.constants import MEMORY_AGENT
from src.features.runs.pricing import model_cost, sandbox_cost
from src.features.runs.repository import create_memory_usage, create_usage, get_spend
from src.features.runs.schemas import MemoryCall, ModelUsage, ToolUsage

SPEND_REACHED = "You've reached your daily limit"
"""What starts the refusal of a run once the user's spend today reached the limit"""


async def spent_today(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, currency: str
) -> Decimal:
    """What user_id's runs cost in currency since midnight UTC, those still going
    included"""
    return await get_spend(
        sessions,
        user_id,
        datetime.combine(datetime.now(UTC).date(), time(), UTC),
        currency,
    )


async def daily_limit_answer(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, settings: SpendSettings
) -> str | None:
    """Why nothing more may start once user_id's runs spent daily_limit since midnight
    UTC, none before"""
    if await spent_today(sessions, user_id, settings.currency) < settings.daily_limit:
        return None

    limit = format_currency(settings.daily_limit, settings.currency, locale="en_US")
    return (
        f"{SPEND_REACHED} of {limit}. You can raise it in Usage, or carry on after it "
        "resets."
    )


def model_usage(
    spend: SpendSettings,
    agent: str,
    provider: str,
    model: str | None,
    usage: UsageMetadata,
) -> ModelUsage:
    """One call of agent's to provider's model that used usage, with its price in
    spend"""
    read = usage.get("input_token_details", {})
    return ModelUsage(
        agent=agent,
        provider=provider,
        model=model,
        input_tokens=usage["input_tokens"],
        output_tokens=usage["output_tokens"],
        reasoning_tokens=usage.get("output_token_details", {}).get("reasoning", 0),
        cached_input_tokens=read.get("cache_read", 0),
        cache_write_input_tokens=read.get("cache_creation", 0)
        + read.get("ephemeral_5m_input_tokens", 0)
        + read.get("ephemeral_1h_input_tokens", 0),
        cost=model_cost(spend, model, usage),
        currency=spend.currency,
    )


async def save_usage(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    run_id: UUID,
    usage: ModelUsage | ToolUsage,
) -> None:
    """Saves one model or tool call of the user's run, logging it when that fails"""
    try:
        await create_usage(sessions, user_id, run_id, usage)
    except SQLAlchemyError:
        structlog.stdlib.get_logger().exception(
            "a call's usage was not saved",
            run_id=str(run_id),
            usage=usage.model_dump(mode="json"),
        )


async def save_sandbox(
    sessions: async_sessionmaker[AsyncSession],
    spend: SpendSettings,
    user_id: UUID,
    run_id: UUID,
    seconds: float,
    vcpus: int,
    memory_mb: int,
) -> None:
    """Saves an E2B sandbox that ran for seconds in the user's run, at its price in
    spend, as a call of sothoth's sandbox tool"""
    await save_usage(
        sessions,
        user_id,
        run_id,
        ToolUsage(
            agent="sothoth",
            tool="sandbox",
            provider="e2b",
            failed=False,
            duration_ms=round(seconds * 1000),
            cost=sandbox_cost(spend, seconds, vcpus, memory_mb),
            currency=spend.currency,
        ),
    )


async def save_memory(
    sessions: async_sessionmaker[AsyncSession],
    spend: SpendSettings,
    user_id: UUID,
    calls: list[MemoryCall],
) -> None:
    """Saves the calls Hindsight's model made for the user that aren't saved yet, at
    its price in spend, as the agent memory's; logs it when that fails"""
    usages: dict[UUID, ModelUsage] = {}
    for call in calls:
        read = call.input_tokens or 0
        thought = call.thoughts_tokens or 0
        written = (call.output_tokens or 0) + thought
        usage = UsageMetadata(
            input_tokens=read,
            output_tokens=written,
            total_tokens=read + written,
            input_token_details={"cache_read": call.cached_tokens or 0},
            output_token_details={"reasoning": thought},
        )
        usages[call.id] = model_usage(
            spend, MEMORY_AGENT, "gateway", call.model, usage
        ).model_copy(update={"created_at": call.ended_at})

    log = structlog.stdlib.get_logger().bind(user_id=str(user_id))
    try:
        saved = await create_memory_usage(sessions, user_id, usages)
    except SQLAlchemyError:
        log.exception("what the user's memories cost was not saved")
        return

    for call_id in saved:
        if usages[call_id].input_tokens == 0:
            log.warning(
                "Hindsight didn't report what a call used", call_id=str(call_id)
            )
