from uuid import UUID

import structlog
from langchain_core.messages.ai import UsageMetadata
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import SpendSettings
from src.features.runs.pricing import model_cost, sandbox_cost
from src.features.runs.repository import create_usage
from src.features.runs.schemas import ModelUsage, ToolUsage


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
    run_id: str,
    usage: ModelUsage | ToolUsage,
) -> None:
    """Saves one model or tool call of the user's run, logging it when that fails"""
    try:
        await create_usage(sessions, user_id, run_id, usage)
    except SQLAlchemyError:
        structlog.stdlib.get_logger().exception(
            "a call's usage was not saved",
            run_id=run_id,
            usage=usage.model_dump(mode="json"),
        )


async def save_sandbox(
    sessions: async_sessionmaker[AsyncSession],
    spend: SpendSettings,
    user_id: UUID,
    run_id: str,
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
    model: str,
    user_id: UUID,
    run_id: str,
    usage: UsageMetadata,
) -> None:
    """Saves what Hindsight's model used to keep what the user said in their run, at its
    price in spend, as the agent memory's call"""
    await save_usage(
        sessions, user_id, run_id, model_usage(spend, "memory", "gateway", model, usage)
    )
