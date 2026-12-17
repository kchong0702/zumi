from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.sothoth.spend_limit_middleware import (
    SPEND_REACHED,
    SpendLimitMiddleware,
)
from src.core.config import ModelPrice, SpendSettings
from tests.conftest import DATABASE_URL, USER, ScriptedChatModel

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _spent(
    database: Engine, run_id: str, output_tokens: int, created_at: datetime
) -> None:
    """Records a run on run_id's thread, created at created_at, that wrote
    output_tokens of gpt-6-luna"""
    with database.begin() as connection:
        spender = connection.execute(
            text(
                "INSERT INTO runs (id, thread_id, client_id, status, input, created_at) "
                "SELECT gen_random_uuid()::text, thread_id, client_id, 'finished', "
                "input, :at FROM runs WHERE id = :run RETURNING id"
            ),
            {"at": created_at, "run": run_id},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO run_model_usage (run_id, agent, provider, model, "
                "input_tokens, output_tokens, reasoning_tokens, cached_input_tokens, "
                "cache_write_input_tokens) VALUES (:run, 'research-agent', 'openai', "
                "'gpt-6-luna', 0, :tokens, 0, 0, 0)"
            ),
            {"run": spender, "tokens": output_tokens},
        )


async def _ask(engine: AsyncEngine, **given: object) -> tuple[str, ScriptedChatModel]:
    """The research call's answer to a question, and its model"""
    model = ScriptedChatModel(replies=[AIMessage("Pods run containers.")])
    graph = create_agent(
        model,
        [],
        middleware=[
            SpendLimitMiddleware(
                engine,
                UUID(USER),
                SpendSettings(
                    daily_usd=5.0,
                    prices={
                        "gpt-6-luna": ModelPrice(
                            input_usd_per_mtok=1.25, output_usd_per_mtok=10.0
                        )
                    },
                ),
            )
        ],
    )
    state = await graph.ainvoke(
        {"messages": [HumanMessage("What does a pod run?")], **given}
    )
    return state["messages"][-1].text, model


async def test_research_is_refused_once_the_users_spend_today_reached_the_limit(
    engine: AsyncEngine, database: Engine, run_id: str
):
    _spent(database, run_id, 500_000, datetime.now(UTC))

    answer, model = await _ask(engine)

    assert answer == (
        f"{SPEND_REACHED} of $5.00, so I can't start this research. The limit "
        "resets at midnight UTC."
    )
    assert model.requests == []


async def test_research_under_the_limit_or_spent_before_today_goes_ahead(
    engine: AsyncEngine, database: Engine, run_id: str
):
    _spent(database, run_id, 499_000, datetime.now(UTC))
    _spent(database, run_id, 10_000_000, datetime.now(UTC) - timedelta(days=2))

    answer, _ = await _ask(engine)

    assert answer == "Pods run containers."


async def test_a_refresh_run_is_never_refused(
    engine: AsyncEngine, database: Engine, run_id: str
):
    _spent(database, run_id, 10_000_000, datetime.now(UTC))

    answer, _ = await _ask(engine, refresh="src_000000000000")

    assert answer == "Pods run containers."
