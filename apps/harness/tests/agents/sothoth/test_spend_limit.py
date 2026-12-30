from decimal import Decimal
from functools import partial
from uuid import UUID, uuid4

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.research_limits_middleware import ResearchLimitsMiddleware
from src.agents.sothoth.spend_limit_middleware import (
    RUN_SPEND_REACHED,
    SPEND_REACHED,
    SpendLimitMiddleware,
    spent_today,
)
from src.core.config import DeepResearchSettings, QuickResearchSettings, SpendSettings
from src.features.runs.repository import create_usage, get_run_spend
from src.features.runs.schemas import ModelUsage, ToolUsage
from tests.conftest import DATABASE_URL, USER, ScriptedChatModel

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


async def _spent(
    sessions: async_sessionmaker[AsyncSession],
    cost: str,
    searches: int = 0,
    run_id: UUID | None = None,
    currency: str = "USD",
) -> None:
    """Records a model call at cost in currency, and searches Tavily answered at a cent
    each, of the user's run run_id, else of a new one"""
    run_id = run_id or uuid4()
    await create_usage(
        sessions,
        UUID(USER),
        run_id,
        ModelUsage(
            agent="research-agent",
            provider="openai",
            model="gpt-6-luna",
            input_tokens=0,
            output_tokens=0,
            reasoning_tokens=0,
            cached_input_tokens=0,
            cache_write_input_tokens=0,
            cost=Decimal(cost),
            currency=currency,
        ),
    )
    for _ in range(searches):
        await create_usage(
            sessions,
            UUID(USER),
            run_id,
            ToolUsage(
                agent="research-agent",
                tool="web_search",
                provider="tavily",
                failed=False,
                duration_ms=0,
                cost=Decimal("0.01"),
                currency=currency,
            ),
        )


async def _ask(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID | None = None,
    **given: object,
) -> tuple[str, ScriptedChatModel]:
    """The research call's answer to a question in the run run_id, and its model"""
    model = ScriptedChatModel(replies=[AIMessage("Pods run containers.")])
    graph = create_agent(
        model,
        [],
        middleware=[
            SpendLimitMiddleware(
                sessions, UUID(USER), run_id or uuid4(), SpendSettings(daily_limit=5.0)
            )
        ],
    )
    state = await graph.ainvoke(
        {"messages": [HumanMessage("What does a pod run?")], **given}
    )
    return state["messages"][-1].text, model


async def test_research_is_refused_once_the_users_spend_today_reached_the_limit(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    await _spent(sessions, "5")

    answer, model = await _ask(sessions)

    assert answer == (
        f"{SPEND_REACHED} of $5.00. You can raise it in Usage, or carry on after it "
        "resets."
    )
    assert model.requests == []


async def test_research_is_refused_once_the_run_that_asks_costs_the_users_limit(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
):
    await _spent(sessions, "0.99", searches=1, run_id=run_id)

    answer, model = await _ask(sessions, run_id)

    assert answer == f"{RUN_SPEND_REACHED}, $1.00, so I can't start this research."
    assert model.requests == []


async def test_research_is_refused_on_what_a_run_still_going_spent(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
):
    await _spent(sessions, "5", run_id=run_id)

    answer, model = await _ask(sessions)

    assert answer.startswith(SPEND_REACHED)
    assert model.requests == []


async def test_research_started_again_stops_on_what_its_run_spent_before(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
):
    spend = SpendSettings(run_limit=10.0, daily_limit=5.0)
    ran: list[str] = []

    async def fetch_source(url: str) -> str:
        """Reads a page"""
        ran.append(url)
        return "Pods run containers."

    await _spent(sessions, "5", run_id=run_id)
    graph = create_agent(
        ScriptedChatModel(
            replies=[
                AIMessage(
                    "",
                    tool_calls=[
                        {
                            "name": "fetch_source",
                            "args": {"url": "https://example.org/"},
                            "id": "call-1",
                        }
                    ],
                ),
                AIMessage("Pods run containers."),
            ]
        ),
        [fetch_source],
        system_prompt="You research.",
        middleware=[
            ResearchLimitsMiddleware(
                QuickResearchSettings(),
                DeepResearchSettings(),
                spend,
                partial(get_run_spend, sessions, run_id, spend.currency),
                partial(spent_today, sessions, UUID(USER), spend.currency),
            )
        ],
    )

    state = await graph.ainvoke({"messages": [HumanMessage("What does a pod run?")]})

    assert ran == []
    assert state["research_limit"] == "spend"


async def test_paid_searches_count_toward_the_users_spend_today(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    await _spent(sessions, "4", searches=100)

    answer, model = await _ask(sessions)

    assert answer.startswith(SPEND_REACHED)
    assert model.requests == []


async def test_what_was_spent_in_another_currency_does_not_count(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
):
    await _spent(sessions, "100", searches=1, run_id=run_id, currency="EUR")

    answer, _ = await _ask(sessions, run_id)

    assert answer == "Pods run containers."


async def test_research_under_the_limit_or_spent_before_today_goes_ahead(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    await _spent(sessions, "100", searches=1)
    with database.begin() as connection:
        for table in ("run_model_usage", "run_tool_usage"):
            connection.execute(
                text(f"UPDATE {table} SET created_at = now() - interval '2 days'")
            )
    await _spent(sessions, "4", searches=99)

    answer, _ = await _ask(sessions)

    assert answer == "Pods run containers."


async def test_a_refresh_run_is_refused_at_the_daily_limit_but_not_at_a_runs_cost(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
):
    await _spent(sessions, "4.99", run_id=run_id)
    under, _ = await _ask(sessions, run_id, refresh=str(uuid4()))
    await _spent(sessions, "0.01")
    over, model = await _ask(sessions, refresh=str(uuid4()))

    assert under == "Pods run containers."
    assert over.startswith(SPEND_REACHED)
    assert model.requests == []
