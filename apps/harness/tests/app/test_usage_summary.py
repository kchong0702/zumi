from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.spend_limit_middleware import spent_today
from src.app.app import create_app
from src.app.container import Container
from tests.conftest import DATABASE_URL, USER, Realm

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _midnight(days_ago: int) -> datetime:
    """The start of the UTC day days_ago"""
    return datetime.combine(datetime.now(UTC).date(), time(), UTC) - timedelta(
        days=days_ago
    )


def _used(
    database: Engine,
    at: datetime,
    *models: tuple[str, str | None, int, int, str],
    tools: tuple[tuple[str, str | None, int, int, str], ...] = (),
    user: str = USER,
    question: str | None = None,
    kept: bool = True,
    currency: str = "USD",
) -> str:
    """A run of user's that ended at at, with a model call for each agent, model, input
    and output tokens and cost, and tool calls, of which some failed, for each tool,
    provider, calls, failures and cost of one, all in currency; its id"""
    run = str(uuid4())
    with database.begin() as connection:
        if kept:
            thread = connection.execute(
                text(
                    "INSERT INTO threads (user_id, kind) VALUES (:user, 'research')"
                    " RETURNING id"
                ),
                {"user": user},
            ).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO runs (id, thread_id, client_id, status, input,"
                    " finished_at) VALUES (:run, :thread, 'app', 'finished', '{}', :at)"
                ),
                {"run": run, "thread": thread, "at": at},
            )
            for role, content in (("user", question), ("assistant", "An answer.")):
                if content is not None:
                    connection.execute(
                        text(
                            "INSERT INTO messages (id, thread_id, run_id, role,"
                            " content) VALUES (gen_random_uuid(), :thread, :run, :role,"
                            " :content)"
                        ),
                        {
                            "thread": thread,
                            "run": run,
                            "role": role,
                            "content": content,
                        },
                    )
        for agent, model, read, written, cost in models:
            connection.execute(
                text(
                    "INSERT INTO run_model_usage (user_id, run_id, created_at, agent,"
                    " provider, model, input_tokens, output_tokens, reasoning_tokens,"
                    " cached_input_tokens, cache_write_input_tokens, cost, currency)"
                    " VALUES (:user, :run, :at, :agent, 'openai', :model, :read,"
                    " :written, 0, 0, 0, :cost, :currency)"
                ),
                {
                    "user": user,
                    "run": run,
                    "at": at,
                    "agent": agent,
                    "model": model,
                    "read": read,
                    "written": written,
                    "cost": cost,
                    "currency": currency,
                },
            )
        for tool, provider, calls, failures, cost in tools:
            connection.execute(
                text(
                    "INSERT INTO run_tool_usage (user_id, run_id, created_at, agent,"
                    " tool, provider, failed, duration_ms, cost, currency) SELECT :user,"
                    " :run, :at, 'zumi', :tool, :provider, call <= :failures, 0, :cost,"
                    " :currency"
                    " FROM generate_series(1, :calls) AS call"
                ),
                {
                    "user": user,
                    "run": run,
                    "at": at,
                    "tool": tool,
                    "provider": provider,
                    "calls": calls,
                    "failures": failures,
                    "cost": cost,
                    "currency": currency,
                },
            )
    return run


def _usage(realm: Realm, **claims: object) -> dict:
    """What GET /usage answers the caller"""
    with TestClient(create_app(Container())) as client:
        response = client.get("/usage", headers=realm.headers(**claims))
    assert response.status_code == 200, response.text
    return response.json()


def test_a_user_who_used_nothing_gets_30_empty_days_and_the_default_limits(
    database: Engine, realm: Realm
):
    summary = _usage(realm)

    assert summary == {
        "days": [
            {"day": _midnight(ago).date().isoformat(), "runs": 0, "cost": 0}
            for ago in range(29, -1, -1)
        ],
        "models": [],
        "tools": [],
        "topRuns": [],
        "defaultRunLimit": 1.0,
        "defaultDailyLimit": 5.0,
        "currency": "USD",
    }


def test_usage_needs_a_token(database: Engine):
    with TestClient(create_app(Container())) as client:
        assert client.get("/usage").status_code == 401


def test_usage_adds_up_days_models_and_tools_of_the_callers_runs_only(
    database: Engine, realm: Realm
):
    _used(
        database,
        _midnight(0),
        ("zumi", "gpt-6-luna", 0, 10_000, "0.1"),
        ("research-agent", "gpt-6-luna", 0, 50_000, "0.5"),
        tools=(
            ("web_search", "tavily", 10, 1, "0.008"),
            ("read_file", None, 3, 2, "0"),
        ),
    )
    _used(
        database,
        _midnight(2) + timedelta(hours=23, minutes=59),
        ("zumi", "gpt-6-luna", 0, 20_000, "0.2"),
        ("zumi", "unpriced", 100, 200, "0"),
        tools=(("web_search", "public_sites", 4, 0, "0"),),
    )
    _used(
        database,
        _midnight(2),
        tools=(("web_search", "tavily", 5, 0, "0.008"),),
        kept=False,
    )
    _used(database, _midnight(29), ("zumi", None, 1, 1, "0"))
    _used(
        database,
        _midnight(29),
        ("memory", "glm-5.3", 900, 100, "0.02"),
        kept=False,
    )
    _used(
        database,
        _midnight(30) + timedelta(hours=23),
        ("old", "gpt-6-luna", 9, 9, "1"),
    )
    _used(
        database,
        _midnight(0),
        ("theirs", "gpt-6-luna", 0, 1_000_000, "10"),
        tools=(("their_tool", "tavily", 9, 9, "0.008"),),
        user=str(uuid4()),
    )

    summary = _usage(realm)

    used = {day["day"]: day for day in summary["days"] if day["runs"] or day["cost"]}
    assert len(summary["days"]) == 30
    assert used == {
        _midnight(29).date().isoformat(): {
            "day": _midnight(29).date().isoformat(),
            "runs": 1,
            "cost": pytest.approx(0.02),
        },
        _midnight(2).date().isoformat(): {
            "day": _midnight(2).date().isoformat(),
            "runs": 2,
            "cost": pytest.approx(0.24),
        },
        _midnight(0).date().isoformat(): {
            "day": _midnight(0).date().isoformat(),
            "runs": 1,
            "cost": pytest.approx(0.68),
        },
    }
    assert summary["models"] == [
        {
            "agent": "research-agent",
            "model": "gpt-6-luna",
            "tokens": 50_000,
            "cost": pytest.approx(0.5),
        },
        {
            "agent": "zumi",
            "model": "gpt-6-luna",
            "tokens": 30_000,
            "cost": pytest.approx(0.3),
        },
        {
            "agent": "memory",
            "model": "glm-5.3",
            "tokens": 1_000,
            "cost": pytest.approx(0.02),
        },
        {"agent": "zumi", "model": "unpriced", "tokens": 300, "cost": 0},
        {"agent": "zumi", "model": None, "tokens": 2, "cost": 0},
    ]
    assert summary["tools"] == [
        {
            "tool": "web_search",
            "provider": "tavily",
            "calls": 15,
            "failures": 1,
            "cost": pytest.approx(0.12),
        },
        {
            "tool": "web_search",
            "provider": "public_sites",
            "calls": 4,
            "failures": 0,
            "cost": None,
        },
        {
            "tool": "read_file",
            "provider": None,
            "calls": 3,
            "failures": 2,
            "cost": None,
        },
    ]


def test_calls_in_another_currency_are_left_out(database: Engine, realm: Realm):
    for cost, currency in (("0.1", "USD"), ("7", "EUR")):
        _used(
            database,
            _midnight(0),
            ("zumi", "gpt-6-luna", 0, 10_000, cost),
            tools=(("web_search", "tavily", 1, 0, cost),),
            currency=currency,
        )

    summary = _usage(realm)

    assert summary["currency"] == "USD"
    assert (summary["days"][-1]["runs"], summary["days"][-1]["cost"]) == (1, 0.2)
    assert [(model["tokens"], model["cost"]) for model in summary["models"]] == [
        (10_000, 0.1)
    ]
    assert [(tool["calls"], tool["cost"]) for tool in summary["tools"]] == [(1, 0.1)]
    assert [run["cost"] for run in summary["topRuns"]] == [0.2]


def test_the_five_most_expensive_runs_that_still_exist_are_listed_in_order(
    database: Engine, realm: Realm
):
    asked = _used(
        database,
        _midnight(3),
        ("zumi", "gpt-6-luna", 0, 30_000, "0.3"),
        ("research-agent", "gpt-6-luna", 0, 30_000, "0.3"),
        question="What does a pod run?",
    )
    searched = _used(
        database,
        _midnight(1),
        ("zumi", "gpt-6-luna", 0, 1_000, "0.01"),
        tools=(("web_search", "tavily", 100, 0, "0.008"),),
    )
    others = [
        _used(database, _midnight(1), ("zumi", "gpt-6-luna", 0, 1_000, cost))
        for cost in ("0.02", "0.05", "0.04", "0.03")
    ]
    _used(database, _midnight(1), ("zumi", "gpt-6-luna", 0, 900_000, "9"), kept=False)
    _used(
        database,
        _midnight(1),
        ("zumi", "gpt-6-luna", 0, 900_000, "9"),
        user=str(uuid4()),
        question="A stranger's question",
    )

    top = _usage(realm)["topRuns"]

    assert [run["runId"] for run in top] == [searched, asked, *others[1:]]
    assert {**top[1], "threadId": None} == {
        "runId": asked,
        "threadId": None,
        "kind": "research",
        "question": "What does a pod run?",
        "finishedAt": _midnight(3).isoformat().replace("+00:00", "Z"),
        "tokens": 60_000,
        "cost": pytest.approx(0.6),
    }
    assert UUID(top[1]["threadId"])
    assert (top[0]["question"], top[0]["cost"]) == (None, pytest.approx(0.81))


async def test_todays_figure_is_what_the_daily_limit_counts(
    database: Engine, realm: Realm, sessions: async_sessionmaker[AsyncSession]
):
    for cost in ("0.0123", "0.5678", "0.00333"):
        _used(
            database,
            _midnight(0),
            ("zumi", "gpt-6-luna", 10, 30, cost),
            ("research-agent", "claude-sonnet-5-5", 10, 10, cost),
            tools=(
                ("web_search", "tavily", 3, 1, "0.008"),
                ("web_search", "exa", 1, 0, "0.007"),
            ),
        )
    _used(database, _midnight(1), ("zumi", "gpt-6-luna", 0, 1_000_000, "10"))

    counted = await spent_today(sessions, UUID(USER), "USD")

    assert counted == Decimal("1.25986")
    assert _usage(realm)["days"][-1]["cost"] == pytest.approx(float(counted))
