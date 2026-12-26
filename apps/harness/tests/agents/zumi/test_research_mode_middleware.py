import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import uuid4

import anyio
import httpx
import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    add_notification_metadata,
)
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphInterrupt
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from openai import RateLimitError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.enums import Mode
from src.agents.zumi.middlewares.async_tasks import AsyncTasksMiddleware
from src.agents.zumi.middlewares.research_mode_middleware import ResearchModeMiddleware
from src.agents.zumi.tools import OpenResearchAgent, research_agent_tool
from src.app.agui import Executable
from src.app.agui.events import SharedState
from src.core.config import DeepResearchSettings
from src.core.runners.runner import Runner
from src.features.threads.enums import ThreadKind
from tests.agents.sothoth.test_notes import _shown
from tests.agents.zumi.test_research_agent import QUIZ, _silent, quizzing
from tests.agents.zumi.test_zumi import HandingOverChatModel
from tests.app.agui.test_events import _run, _states


def _research_mode(open_research_agent: OpenResearchAgent) -> ResearchModeMiddleware:
    """ResearchModeMiddleware for research mode turns, which start no task"""
    return ResearchModeMiddleware(
        open_research_agent,
        cast(async_sessionmaker[AsyncSession], None),
        cast(Runner, None),
    )


def _zumi(
    open_research_agent: OpenResearchAgent,
    zumi: HandingOverChatModel | None = None,
    checkpointer: InMemorySaver | None = None,
) -> CompiledStateGraph:
    """Zumi with only research mode and ask_research_agent, on zumi, a model that
    hands each message over by default"""
    return create_agent(
        zumi or HandingOverChatModel(replies=[]),
        [research_agent_tool(open_research_agent)],
        middleware=[_research_mode(open_research_agent)],
        checkpointer=checkpointer or InMemorySaver(),
    )


async def _research_turn(graph: CompiledStateGraph, text: str) -> dict[str, Any]:
    """Zumi's state after a research mode turn of text on its one thread"""
    return await graph.ainvoke(
        {"messages": [HumanMessage(text)], "mode": Mode.research},
        {"configurable": {"thread_id": "zumi"}},
    )


async def test_links_in_a_task_report_are_not_counted_as_links_the_user_gave():
    update = await _research_mode(_silent).abefore_agent(
        {
            "messages": [
                HumanMessage("Look at https://example.org/mine"),
                add_notification_metadata(
                    HumanMessage("Report: see https://example.org/web"),
                    source="async_subagent",
                ),
            ],
            "pasted_links": ["https://example.org/mine"],
            "mode": Mode.normal,
        },
        cast(Runtime, None),
    )

    assert update == {"pasted_links": ["https://example.org/mine"]}


async def test_a_research_turn_whose_research_agent_streams_nothing_gives_a_fixed_answer():
    zumi = HandingOverChatModel(replies=[])

    state = await _research_turn(_zumi(_silent, zumi), "What is Kamal?")

    assert [(m.type, m.name, m.text) for m in state["messages"][1:]] == [
        ("ai", None, ""),
        ("tool", "ask_research_agent", "The research agent answered the user."),
        ("ai", "research-agent", "The research agent gave no answer."),
    ]
    assert state["notes"] == {}
    assert zumi.tool_choices == ["ask_research_agent"]


async def test_a_normal_turn_leaves_zumis_model_free_to_answer_without_the_research_agent():
    zumi = HandingOverChatModel(replies=[AIMessage("Hi.")])

    state = await _zumi(_silent, zumi).ainvoke(
        {"messages": [HumanMessage("Hi")], "mode": Mode.normal},
        {"configurable": {"thread_id": "zumi"}},
    )

    assert state["messages"][-1].text == "Hi."
    assert zumi.tool_choices == [None]


@pytest.mark.parametrize(
    ("mode", "forced"),
    [
        (Mode.normal, None),
        (Mode.research, "ask_research_agent"),
        (Mode.deep_research, "start_async_task"),
    ],
)
async def test_zumi_picks_quick_or_deep_research_only_in_normal_mode(
    mode: Mode, forced: str | None
):
    asked: list[ModelRequest] = []

    async def model(request: ModelRequest) -> ModelResponse:
        asked.append(request)
        return ModelResponse(result=[AIMessage("")])

    tasks = AsyncTasksMiddleware(
        cast(async_sessionmaker[AsyncSession], None),
        cast(Runner, None),
        DeepResearchSettings(),
        1,
    )
    await _research_mode(_silent).awrap_model_call(
        ModelRequest(
            model=HandingOverChatModel(replies=[]),
            messages=[HumanMessage("Compare three vector databases")],
            tools=[research_agent_tool(_silent), *tasks.tools],
            state={
                "messages": [HumanMessage("Compare three vector databases")],
                "mode": mode,
            },
        ),
        model,
    )

    [request] = asked
    assert {"ask_research_agent", "start_async_task"} <= {
        tool.name for tool in request.tools if not isinstance(tool, dict)
    }
    assert request.tool_choice == forced


async def test_a_research_turn_keeps_each_quiz_it_wrote_in_the_thread_before_its_answer():
    state = await _research_turn(_zumi(quizzing), "Quiz me on pods")

    *quizzes, answer = state["messages"][3:]
    assert [QUIZ in quiz.text for quiz in quizzes] == [True]
    assert answer.text == "Your quiz on pods is ready."


class SavingGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        yield {
            "messages": [HumanMessage("What is Kamal?")],
            "notes": {"kamal.md": ["Draft."]},
        }
        yield {
            "messages": [AIMessage("Kamal deploys containers.")],
            "notes": {"kamal.md": ["Saved."]},
            "saved_notes": {"kamal.md": ["Saved."]},
        }


@asynccontextmanager
async def _saving() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, SavingGraph())


async def test_a_research_turn_keeps_the_notes_its_research_call_saved():
    state = await _research_turn(_zumi(_saving), "What is Kamal?")

    assert state["notes"] == {"kamal.md": ["Saved."]}
    assert state["saved_notes"] == {"kamal.md": ["Saved."]}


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
        "src.agents.zumi.middlewares.research_mode_middleware.adispatch_custom_event",
        send,
    )
    turn = asyncio.create_task(
        _research_turn(_zumi(open_research_agent), "What is Kamal?")
    )

    await sending.wait()
    turn.cancel()

    with pytest.raises(asyncio.CancelledError):
        await turn
    assert len(opened) == 1
    assert closed == opened


class FailingAfterSaveGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        yield {
            "messages": [AIMessage("Kamal deploys containers.")],
            "notes": {"kamal.md": ["Saved."]},
            "saved_notes": {"kamal.md": ["Saved."]},
        }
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


def _served(checkpointer: InMemorySaver) -> Executable:
    """Zumi with only research modes, whose research call fails after its save, on a
    new graph for each run"""

    @asynccontextmanager
    async def open_graph(*_: object) -> AsyncIterator[CompiledStateGraph]:
        yield _zumi(_failing_after_save, checkpointer=checkpointer)

    return Executable(
        name="zumi",
        model_provider="openai",
        shared_state={"notes": "saved_notes"},
        thread_kinds=frozenset({ThreadKind.general}),
        open_graph=open_graph,
    )


SAVED = {"notes": {"kamal.md": ["Saved."]}}


async def test_a_research_call_that_fails_after_its_save_keeps_the_saved_notes():
    served = _served(InMemorySaver())
    thread = str(uuid4())
    shared = SharedState()

    failed = await _run(
        served, thread, "Kamal?", shared=shared, props={"mode": Mode.research}
    )
    events = await _run(served, thread, "Pods?", props={"mode": Mode.research})

    assert failed[-1] == {**failed[-1], "type": "RUN_ERROR"}
    assert "Listing the sources failed" in str(failed[-1]["message"])
    assert [e.get("content") for e in failed if e["type"] == "TOOL_CALL_RESULT"] == [
        "The research agent failed: Listing the sources failed"
    ]
    assert _shown(failed) == shared.saved == SAVED
    assert _states(events)[0] == {"type": "STATE_SNAPSHOT", "snapshot": SAVED}


async def test_a_failed_research_call_taken_over_after_keeping_its_notes_fails():
    served = _served(InMemorySaver())
    thread = str(uuid4())
    run_id = str(uuid4())

    await _run(served, thread, "Kamal?", run_id, props={"mode": Mode.research})
    events = await _run(
        served, thread, "Kamal?", run_id, resumed=True, props={"mode": Mode.research}
    )

    assert _states(events)[0] == {"type": "STATE_SNAPSHOT", "snapshot": SAVED}
    assert events[-1] == {
        **events[-1],
        "type": "RUN_ERROR",
        "message": "The research agent failed",
    }


async def test_a_failed_research_call_taken_over_never_raises_another_runs_error():
    graph = _zumi(_failing_after_save)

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
    run_id = str(uuid4())

    await _run(served, thread, "Kamal?", run_id, props={"mode": Mode.research})
    await _run(served, str(uuid4()), "Pods?", props={"mode": Mode.research})
    events = await _run(
        served, thread, "Kamal?", run_id, resumed=True, props={"mode": Mode.research}
    )

    assert events[-1] == {
        **events[-1],
        "type": "RUN_ERROR",
        "message": "The research agent failed",
    }


class InterruptedGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        raise GraphInterrupt()
        yield


@asynccontextmanager
async def _interrupted() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, InterruptedGraph())


async def test_an_interrupt_in_a_research_call_reaches_zumis_graph():
    graph = _zumi(_interrupted)

    await _research_turn(graph, "What is Kamal?")

    state = await graph.aget_state({"configurable": {"thread_id": "zumi"}})
    assert state.next == ("tools",)
    assert not any(isinstance(m, ToolMessage) for m in state.values["messages"])
