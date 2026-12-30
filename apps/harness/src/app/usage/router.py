from datetime import UTC, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from src.auth.dependencies import current_user
from src.auth.schemas import User
from src.core.config import SpendSettings
from src.features.usage.repository import (
    list_days,
    list_models,
    list_tools,
    list_top_runs,
)
from src.features.usage.schemas import (
    DayUsage,
    ModelCost,
    RunCost,
    ToolCost,
    UsageSummary,
)

router = APIRouter(prefix="/usage")

DAYS = 30
"""How many UTC days the summary covers, today included"""

TOP_RUNS = 5
"""How many of the most expensive runs the summary lists"""


@router.get("")
async def usage(
    request: Request, user: Annotated[User, Depends(current_user)]
) -> UsageSummary:
    """What the caller's runs of the last 30 UTC days used and cost"""
    spend: SpendSettings = request.app.state.spend
    first = datetime.now(UTC).date() - timedelta(days=DAYS - 1)
    since = datetime.combine(first, time(), UTC)

    async with request.app.state.sessions() as session:
        days = {
            day: (runs, cost)
            for day, runs, cost in await list_days(
                session, user.id, since, spend.currency
            )
        }
        models = await list_models(session, user.id, since, spend.currency)
        tools = await list_tools(session, user.id, since, spend.currency)
        top_runs = await list_top_runs(
            session, user.id, since, spend.currency, TOP_RUNS
        )

    return UsageSummary(
        days=[
            DayUsage(day=day, runs=runs, cost=float(cost))
            for day in (first + timedelta(days=passed) for passed in range(DAYS))
            for runs, cost in [days.get(day, (0, 0))]
        ],
        models=[
            ModelCost(agent=agent, model=model, tokens=tokens, cost=float(cost))
            for agent, model, tokens, cost in models
        ],
        tools=[
            ToolCost(
                tool=tool,
                provider=provider,
                calls=calls,
                failures=failures,
                cost=float(cost) or None,
            )
            for tool, provider, calls, failures, cost in tools
        ],
        top_runs=[
            RunCost(
                run_id=run,
                thread_id=thread,
                kind=kind,
                question=question,
                finished_at=finished_at,
                tokens=tokens,
                cost=float(cost),
            )
            for run, thread, kind, question, finished_at, tokens, cost in top_runs
        ],
        default_run_limit=spend.run_limit,
        default_daily_limit=spend.daily_limit,
        currency=spend.currency,
    )
