from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, add_notification_metadata
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphInterrupt
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.enums import Mode
from src.agents.zumi.async_tasks import StartRun
from src.agents.zumi.research_mode_middleware import ModeState, ResearchModeMiddleware
from src.agents.zumi.tools import OpenResearchAgent
from src.app.agui import ServedAgent
from src.app.agui.events import _SharedState
from tests.agents.sothoth.test_notes import _shown
from tests.agents.zumi.test_research_agent import QUIZ, _silent, quizzing
from tests.agents.zumi.test_zumi import UncallableChatModel
from tests.app.agui.test_events import _run, _states


def _research_mode(open_research_agent: OpenResearchAgent) -> ResearchModeMiddleware:
    """ResearchModeMiddleware for research mode turns, which start no task"""
    return ResearchModeMiddleware(
        open_research_agent, cast(AsyncEngine, None), cast(StartRun, None)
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
    update = await _research_mode(_silent).abefore_agent(
        {"messages": [HumanMessage("What is Kamal?")], "mode": Mode.research},
        cast(Runtime, None),
    )

    assert update is not None
    assert [message.text for message in update["messages"]] == [
        "The research agent gave no answer."
    ]
    assert update["notes"] == {}


async def test_a_research_turn_keeps_each_quiz_it_wrote_in_the_thread_before_its_answer():
    update = await _research_mode(quizzing).abefore_agent(
        {"messages": [HumanMessage("Quiz me on pods")], "mode": Mode.research},
        cast(Runtime, None),
    )

    assert update is not None
    *quizzes, answer = update["messages"]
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
    async def research_turn(state: dict[str, Any]) -> dict[str, Any] | None:
        return await _research_mode(_saving).abefore_agent(
            cast(ModeState, state), cast(Runtime, None)
        )

    update = await RunnableLambda(research_turn).ainvoke(
        {"messages": [HumanMessage("What is Kamal?")], "mode": Mode.research}
    )

    assert update is not None
    assert update["notes"] == {"kamal.md": ["Saved."]}
    assert update["saved_notes"] == {"kamal.md": ["Saved."]}


class FailingAfterSaveGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        yield {
            "messages": [AIMessage("Kamal deploys containers.")],
            "notes": {"kamal.md": ["Saved."]},
            "saved_notes": {"kamal.md": ["Saved."]},
        }
        raise RuntimeError("Listing the sources failed")


@asynccontextmanager
async def _failing_after_save() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, FailingAfterSaveGraph())


def _served(checkpointer: InMemorySaver) -> ServedAgent:
    """Zumi with only research modes, whose research call fails after its save, on a
    new graph for each run"""

    @asynccontextmanager
    async def open_graph(*_: object) -> AsyncIterator[CompiledStateGraph]:
        yield create_agent(
            UncallableChatModel(replies=[]),
            middleware=[_research_mode(_failing_after_save)],
            checkpointer=checkpointer,
        )

    return ServedAgent(
        name="zumi",
        model_provider="openai",
        shared_state={"notes": "saved_notes"},
        open_graph=open_graph,
    )


SAVED = {"notes": {"kamal.md": ["Saved."]}}


async def test_a_research_call_that_fails_after_its_save_keeps_the_saved_notes():
    served = _served(InMemorySaver())
    thread = str(uuid4())
    shared = _SharedState()

    failed = await _run(
        served, thread, "Kamal?", shared=shared, props={"mode": Mode.research}
    )
    events = await _run(served, thread, "Pods?", props={"mode": Mode.research})

    assert failed[-1] == {**failed[-1], "type": "RUN_ERROR"}
    assert "Listing the sources failed" in str(failed[-1]["message"])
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
    graph = create_agent(
        UncallableChatModel(replies=[]),
        middleware=[_research_mode(_failing_after_save)],
        checkpointer=InMemorySaver(),
    )

    @asynccontextmanager
    async def open_graph(*_: object) -> AsyncIterator[CompiledStateGraph]:
        yield graph

    served = ServedAgent(
        name="zumi",
        model_provider="openai",
        shared_state={"notes": "saved_notes"},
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
    with pytest.raises(GraphInterrupt):
        await _research_mode(_interrupted).abefore_agent(
            {"messages": [HumanMessage("What is Kamal?")], "mode": Mode.research},
            cast(Runtime, None),
        )
