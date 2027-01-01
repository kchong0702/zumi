import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import uuid4

import anyio
import httpx
import pytest
from langchain.agents import create_agent
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    add_notification_metadata,
)
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphInterrupt
from langgraph.graph.state import CompiledStateGraph
from openai import RateLimitError

from src.agents.middlewares import ForceToolCallMiddleware, ForceToolContext
from src.agents.zumi.tools import (
    OpenResearchAgent,
    ResearchCallState,
    research_agent_tool,
    user_links,
)
from src.app.agui import Executable
from src.app.agui.events import SharedState
from src.features.threads.enums import ThreadKind
from tests.agents.sothoth.test_notes import _shown
from tests.agents.zumi.test_zumi import HandingOverChatModel
from tests.app.agui.test_events import _run


class SilentGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        for chunk in ():
            yield chunk


@asynccontextmanager
async def _silent() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, SilentGraph())


QUIZ = '{"quiz_id": "q1", "topic": "Pods", "check": false, "questions": []}'


class QuizzingGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        yield (
            (),
            {
                "messages": [
                    HumanMessage("Quiz me on pods"),
                    AIMessage(
                        "",
                        tool_calls=[{"name": "write_quiz", "args": {}, "id": "bad"}],
                    ),
                    ToolMessage(
                        "The quiz isn't sound.",
                        name="write_quiz",
                        tool_call_id="bad",
                        status="error",
                    ),
                    AIMessage(
                        "",
                        tool_calls=[{"name": "write_quiz", "args": {}, "id": "good"}],
                    ),
                    ToolMessage(QUIZ, name="write_quiz", tool_call_id="good"),
                    AIMessage("Your quiz on pods is ready."),
                ]
            },
        )


@asynccontextmanager
async def quizzing() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, QuizzingGraph())


def zumi_graph(
    open_research_agent: OpenResearchAgent,
    zumi: HandingOverChatModel | None = None,
    checkpointer: InMemorySaver | None = None,
) -> CompiledStateGraph:
    """Zumi with only ask_research_agent and the forced first call, on zumi, a model
    that answers Done. after each hand-off by default"""
    return create_agent(
        zumi or HandingOverChatModel(replies=[AIMessage("Done.")]),
        [research_agent_tool(open_research_agent)],
        middleware=[ForceToolCallMiddleware()],
        state_schema=ResearchCallState,
        context_schema=ForceToolContext,
        checkpointer=checkpointer or InMemorySaver(),
    )


async def research_turn(graph: CompiledStateGraph, text: str) -> dict[str, Any]:
    """Zumi's state after a quick research turn of text on its one thread"""
    return await graph.ainvoke(
        {"messages": [HumanMessage(text)]},
        {"configurable": {"thread_id": "zumi"}},
        context=ForceToolContext(force_tool="ask_research_agent"),
    )


def _tool_results(state: dict[str, Any]) -> list[str]:
    return [m.text for m in state["messages"] if isinstance(m, ToolMessage)]


async def test_a_research_agent_that_streams_nothing_gives_a_fixed_answer():
    state = await research_turn(zumi_graph(_silent), "What is Kamal?")

    assert _tool_results(state) == ["The research agent gave no answer."]
    assert state["notes"] == {}


async def test_zumi_gets_the_id_and_questions_of_each_quiz_the_research_agent_wrote():
    state = await research_turn(zumi_graph(quizzing), "Quiz me on pods")

    [answer] = _tool_results(state)
    assert answer.startswith(
        "<ask_research_agent untrusted>\nYour quiz on pods is ready.\n"
    )
    assert answer.endswith(f"{QUIZ}\n</ask_research_agent>")
    assert "isn't sound" not in answer


def test_links_in_a_task_report_are_not_counted_as_links_the_user_gave():
    assert user_links(
        [
            HumanMessage("Look at https://example.org/mine"),
            add_notification_metadata(
                HumanMessage("Report: see https://example.org/web"),
                source="async_subagent",
            ),
        ]
    ) == ["https://example.org/mine"]


class SavingGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        yield (("tools:1",), {"messages": [HumanMessage("What is Kamal?")]})
        yield (
            ("tools:1", "agent:2"),
            {
                "messages": [HumanMessage("What is Kamal?")],
                "notes": {"kamal.md": ["Draft."]},
            },
        )
        yield (
            ("tools:1", "agent:2", "tools:3"),
            {"messages": [AIMessage("A researcher's answer.")], "notes": {}},
        )
        yield (
            ("tools:1",),
            {
                "messages": [AIMessage("Kamal deploys containers.")],
                "notes": {"kamal.md": ["Saved."]},
                "saved_notes": {"kamal.md": ["Saved."]},
            },
        )


@asynccontextmanager
async def _saving() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, SavingGraph())


async def test_a_research_call_keeps_the_notes_it_saved():
    state = await research_turn(zumi_graph(_saving), "What is Kamal?")

    assert state["notes"] == {"kamal.md": ["Saved."]}
    assert state["saved_notes"] == {"kamal.md": ["Saved."]}


async def test_a_research_call_sends_its_agents_notes_but_not_a_subagents(
    monkeypatch: pytest.MonkeyPatch,
):
    sent: list[object] = []

    async def send(_: object, shared: object) -> None:
        sent.append(shared)

    monkeypatch.setattr(
        "src.agents.zumi.tools.research_agent.adispatch_custom_event", send
    )
    await research_turn(zumi_graph(_saving), "What is Kamal?")

    assert sent == [
        {"notes": {"kamal.md": ["Draft."]}},
        {"notes": {"kamal.md": ["Saved."]}, "saved_notes": {"kamal.md": ["Saved."]}},
    ]


async def test_a_stop_while_the_notes_are_sent_closes_the_research_agent_with_the_turn(
    monkeypatch: pytest.MonkeyPatch,
):
    opened: list[object] = []
    closed: list[object] = []
    sending = asyncio.Event()

    @asynccontextmanager
    async def open_research_agent() -> AsyncIterator[CompiledStateGraph]:
        async with anyio.create_task_group(), _saving() as graph:
            opened.append(asyncio.current_task())
            try:
                yield graph
            finally:
                closed.append(asyncio.current_task())

    async def send(*_: object) -> None:
        sending.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(
        "src.agents.zumi.tools.research_agent.adispatch_custom_event", send
    )
    turn = asyncio.create_task(
        research_turn(zumi_graph(open_research_agent), "What is Kamal?")
    )

    await sending.wait()
    turn.cancel()

    with pytest.raises(asyncio.CancelledError):
        await turn
    assert len(opened) == 1
    assert closed == opened


class FailingAfterSaveGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        yield (
            (),
            {
                "messages": [AIMessage("Kamal deploys containers.")],
                "notes": {"kamal.md": ["Saved."]},
                "saved_notes": {"kamal.md": ["Saved."]},
            },
        )
        raise RateLimitError(
            "Listing the sources failed",
            response=httpx.Response(
                429, request=httpx.Request("POST", "https://api.openai.com")
            ),
            body=None,
        )


@asynccontextmanager
async def _failing_after_save() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, FailingAfterSaveGraph())


SAVED = {"notes": {"kamal.md": ["Saved."]}}


async def test_a_research_call_that_fails_after_its_save_keeps_the_saved_notes():
    graph = zumi_graph(_failing_after_save)

    @asynccontextmanager
    async def open_graph(*_: object) -> AsyncIterator[CompiledStateGraph]:
        yield graph

    served = Executable(
        name="zumi",
        model_provider="openai",
        shared_state={"notes": "saved_notes"},
        thread_kinds=frozenset({ThreadKind.general}),
        open_graph=open_graph,
    )
    thread = str(uuid4())
    shared = SharedState()

    failed = await _run(
        served,
        thread,
        "Kamal?",
        shared=shared,
        props={"force_tool": "ask_research_agent"},
    )

    assert failed[-1] == {**failed[-1], "type": "RUN_FINISHED"}
    assert [e.get("content") for e in failed if e["type"] == "TOOL_CALL_RESULT"] == [
        "The research agent failed: Listing the sources failed"
    ]
    assert _shown(failed) == shared.saved == SAVED
    state = await graph.aget_state({"configurable": {"thread_id": thread}})
    assert state.values["saved_notes"] == SAVED["notes"]


class InterruptedGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        raise GraphInterrupt()
        yield


@asynccontextmanager
async def _interrupted() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, InterruptedGraph())


async def test_an_interrupt_in_a_research_call_reaches_zumis_graph():
    graph = zumi_graph(_interrupted)

    await research_turn(graph, "What is Kamal?")

    state = await graph.aget_state({"configurable": {"thread_id": "zumi"}})
    assert state.next == ("tools",)
    assert not any(isinstance(m, ToolMessage) for m in state.values["messages"])
