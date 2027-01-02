import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import override
from uuid import UUID, uuid4

import anthropic
import httpx
import openai
import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, LLMResult
from langchain_openai import ChatOpenAI
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import capture_logs

from src.app.agui.usage import RunUsage
from src.core.config import SpendSettings, get_settings
from src.features.runs.repository import create_usage
from src.features.runs.schemas import ModelUsage, ToolUsage
from tests.conftest import DATABASE_URL, USER, KeptUsage
from tests.features.conftest import _rows

ESTIMATED = "a model call's cost is an estimate"

needs_postgres = pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)


async def test_a_call_that_ends_as_the_run_is_cancelled_is_still_saved_once():
    saved: list[ModelUsage | ToolUsage] = []
    saving = asyncio.Event()

    class SlowUsage(KeptUsage):
        @override
        async def _save(self, usage: ModelUsage | ToolUsage) -> None:
            saving.set()
            await asyncio.sleep(0.05)
            saved.append(usage)

    usage = SlowUsage(SpendSettings())
    call = uuid4()
    await usage.on_tool_start({"name": "look_up_name"}, "", run_id=call)
    ending = asyncio.create_task(usage.on_tool_end("Ada", run_id=call))
    await saving.wait()

    ending.cancel()
    await usage.saved()

    assert [(row.agent, row.failed) for row in saved] == [("research-agent", False)]


async def _asked(usage: RunUsage, *streamed: AIMessageChunk) -> UUID:
    """A call of gpt-6-luna's that sent 4,000 letters, about 1,000 tokens, and streamed
    these chunks"""
    call = uuid4()
    await usage.on_chat_model_start(
        {},
        [[HumanMessage("a" * 4_000)]],
        run_id=call,
        metadata={"ls_model_name": "gpt-6-luna"},
        invocation_params={"tools": [{"name": "b" * 400}]},
    )
    for chunk in streamed:
        await usage.on_llm_new_token(
            chunk.text, chunk=ChatGenerationChunk(message=chunk), run_id=call
        )
    return call


REPORTED = AIMessageChunk(
    "", usage_metadata=UsageMetadata(input_tokens=70, output_tokens=1, total_tokens=71)
)

TEXT = AIMessageChunk("c" * 2_000)


@pytest.mark.parametrize(
    ("streamed", "read", "written"),
    [((), 1_107, 0), ((TEXT, TEXT), 1_107, 1_005), ((REPORTED, TEXT), 70, 505)],
    ids=["nothing", "text", "input reported"],
)
@pytest.mark.parametrize("ending", ["failed", "stopped", "never ended"])
async def test_a_call_that_did_not_finish_costs_an_estimate_once(
    ending: str, streamed: tuple[AIMessageChunk, ...], read: int, written: int
):
    usage = KeptUsage(get_settings().spend)
    errors = {"failed": ConnectionError(), "stopped": asyncio.CancelledError()}

    with capture_logs() as logs:
        call = await _asked(usage, *streamed)
        if ending in errors:
            await usage.on_llm_error(errors[ending], run_id=call)
        await usage.saved()
        await usage.on_llm_error(asyncio.CancelledError(), run_id=call)

    [tokens] = usage.agent_usage()
    assert tokens["inputTokens"] == pytest.approx(read, abs=5)
    assert tokens["outputTokens"] == pytest.approx(written, abs=5)
    assert (
        await usage.run_spent()
        == (
            tokens["inputTokens"] * Decimal("0.1")
            + tokens["outputTokens"] * Decimal("0.5")
        )
        / 1_000_000
    )
    assert [log["event"] for log in logs] == [ESTIMATED]


async def test_a_call_that_finishes_without_usage_costs_an_estimate():
    usage = KeptUsage(get_settings().spend)

    with capture_logs() as logs:
        call = await _asked(usage)
        await usage.on_llm_end(
            LLMResult(generations=[[ChatGeneration(message=AIMessage("c" * 4_000))]]),
            run_id=call,
        )

    [tokens] = usage.agent_usage()
    assert tokens["inputTokens"] == pytest.approx(1_107, abs=5)
    assert tokens["outputTokens"] == pytest.approx(1_005, abs=5)
    assert [log["event"] for log in logs] == [ESTIMATED]


async def test_a_call_its_provider_refused_costs_nothing():
    usage = KeptUsage(get_settings().spend)
    refused = openai.RateLimitError(
        "Too many requests",
        response=httpx.Response(429, request=httpx.Request("POST", "https://ai.test")),
        body=None,
    )

    await usage.on_llm_error(refused, run_id=await _asked(usage))
    await usage.saved()

    assert usage.agent_usage() == []


async def _hang_up(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Drops a connection without an answer"""
    writer.close()


async def _never_answer(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Keeps a connection open past the client's timeout"""
    await asyncio.sleep(0.5)
    writer.close()


@pytest.mark.parametrize("family", [ChatOpenAI, ChatAnthropic])
@pytest.mark.parametrize(
    ("answer", "calls"),
    [(None, 0), (_hang_up, 1), (_never_answer, 1)],
    ids=["down", "dropped", "too slow"],
)
async def test_only_a_call_that_never_reached_its_provider_costs_nothing(
    answer: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]
    | None,
    calls: int,
    family: type[ChatOpenAI | ChatAnthropic],
):
    usage = KeptUsage(get_settings().spend)
    server = await asyncio.start_server(answer or _hang_up, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    if answer is None:
        server.close()
    model = family.model_validate(
        {
            "model": "gpt-6-luna",
            "api_key": "no-key",
            "base_url": f"http://127.0.0.1:{port}",
            "timeout": 0.2,
            "max_retries": 0,
        }
    )

    with pytest.raises((openai.APIConnectionError, anthropic.APIConnectionError)):
        await model.ainvoke("Hello", config={"callbacks": [usage]})
    await usage.saved()
    server.close()

    assert len(usage.agent_usage()) == calls


async def test_a_provider_without_a_price_is_logged_as_an_error():
    usage = KeptUsage(get_settings().spend)
    call = uuid4()

    with capture_logs() as logs:
        await usage.on_tool_start({"name": "web_search"}, "", run_id=call)
        await usage.on_tool_end(
            ToolMessage(
                "Found.",
                tool_call_id="call-1",
                artifact={"structured_content": {"provider": "newcomer"}},
            ),
            run_id=call,
        )

    assert await usage.run_spent() == 0
    assert [(log["log_level"], log["event"], log["provider"]) for log in logs] == [
        ("error", "a tool provider has no price", "newcomer")
    ]


@pytest.mark.postgres
@needs_postgres
async def test_a_save_that_failed_is_tried_once_more_when_the_run_ends(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    usage = RunUsage(
        "greeter", "openai", get_settings().spend, sessions, UUID(USER), uuid4()
    )
    call = uuid4()

    with capture_logs() as logs:
        with database.begin() as connection:
            connection.execute(text("ALTER TABLE run_tool_usage RENAME TO away"))
        await usage.on_tool_start({"name": "look_up_name"}, "", run_id=call)
        await usage.on_tool_end("Ada", run_id=call)
        with database.begin() as connection:
            connection.execute(text("ALTER TABLE away RENAME TO run_tool_usage"))
        before = _rows(database, "SELECT tool FROM run_tool_usage")
        await usage.saved()
        await usage.saved()

    assert before == []
    assert _rows(database, "SELECT tool FROM run_tool_usage") == [
        {"tool": "look_up_name"}
    ]
    assert logs == []


@pytest.mark.postgres
@needs_postgres
async def test_a_call_saved_already_is_never_saved_twice(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    call = ToolUsage(
        agent="greeter",
        tool="web_search",
        provider=None,
        failed=False,
        duration_ms=3,
        created_at=datetime(2026, 12, 25, 23, 59, tzinfo=UTC),
        cost=Decimal("0.008"),
        currency="USD",
    )

    run = uuid4()
    for usage in (call, call, call.model_copy(update={"provider": "tavily"})):
        await create_usage(sessions, UUID(USER), run, usage)

    assert _rows(
        database, "SELECT provider, created_at FROM run_tool_usage ORDER BY id"
    ) == [
        {"provider": None, "created_at": call.created_at},
        {"provider": "tavily", "created_at": call.created_at},
    ]
