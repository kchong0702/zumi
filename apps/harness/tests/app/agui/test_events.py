import asyncio
from collections.abc import AsyncIterator, Collection
from contextlib import aclosing, asynccontextmanager
from typing import NotRequired
from uuid import UUID, uuid4

import anyio
import pytest
from ag_ui.core import ResumeEntry, RunAgentInput, UserMessage
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from src.app.agui import Executable
from src.app.agui.events import SharedState, agent_events
from src.core.config import SpendSettings
from src.features.threads.enums import ThreadKind
from tests.conftest import KeptUsage

Event = dict[str, object]


class NotesState(MessagesState):
    notes: NotRequired[dict[str, list[str] | None]]
    saved_notes: NotRequired[dict[str, list[str] | None]]


def _write(state: NotesState) -> dict[str, object]:
    return {"notes": {"kamal.md": [state["messages"][-1].text]}}


def _save(state: NotesState) -> dict[str, object]:
    if state["messages"][-1].text == "Fail.":
        raise RuntimeError("The save failed")
    if state["messages"][-1].text == "Ask.":
        interrupt("Save the note?")
    return {"saved_notes": state["notes"]}


def _answer(state: NotesState) -> dict[str, object]:
    if state["messages"][-1].text == "Stop.":
        raise RuntimeError("The run stopped after its save")
    return {"messages": [AIMessage("Saved.")]}


def _served() -> Executable:
    """An agent sharing notes that writes the message's text as its note, saves it,
    then answers, failing the save on Fail., asking first on Ask. and failing after
    the save on Stop."""
    graph = (
        StateGraph(NotesState)
        .add_node(_write)
        .add_node(_save)
        .add_node(_answer)
        .add_edge(START, "_write")
        .add_edge("_write", "_save")
        .add_edge("_save", "_answer")
        .compile(checkpointer=InMemorySaver())
        .with_config(recursion_limit=10)
    )

    @asynccontextmanager
    async def open_graph(*_: object) -> AsyncIterator[CompiledStateGraph]:
        yield graph

    return Executable(
        name="notes",
        model_provider="openai",
        shared_state={"notes": "saved_notes"},
        thread_kinds=frozenset({ThreadKind.general}),
        open_graph=open_graph,
    )


async def _run(
    served: Executable,
    thread: str,
    text: str,
    run_id: str | None = None,
    resumed: bool = False,
    answer: str | None = None,
    shared: SharedState | None = None,
    props: dict[str, object] | None = None,
) -> list[Event]:
    """The events after RUN_STARTED of a run of text, with props as its forwarded
    props, on thread, or of yes to the interrupt answer names, keeping its shared state
    in shared"""
    turn = RunAgentInput(
        thread_id=thread,
        run_id=run_id or str(uuid4()),
        state={},
        messages=[]
        if answer
        else [UserMessage(id=run_id or str(uuid4()), content=text)],
        tools=[],
        context=[],
        forwarded_props=props or {},
        resume=[ResumeEntry(interrupt_id=answer, status="resolved", payload="Yes.")]
        if answer
        else None,
    )
    return [
        event.model_dump(mode="json", by_alias=True, exclude_none=True)
        async for event in agent_events(
            served,
            turn,
            uuid4(),
            KeptUsage(SpendSettings()),
            shared or SharedState(),
            resumed,
            False,
            None,
            {"configurable": {"thread_id": thread}},
        )
    ]


def _states(events: list[Event]) -> list[Event]:
    return [
        event for event in events if event["type"] in ("STATE_SNAPSHOT", "STATE_DELTA")
    ]


async def test_a_cancel_while_an_event_is_sent_stays_itself_when_the_agent_closes():
    error = asyncio.CancelledError()
    served = _served()

    @asynccontextmanager
    async def open_graph(
        run_id: UUID, run_tokens: None, user_id: UUID, off: Collection[str]
    ) -> AsyncIterator[CompiledStateGraph]:
        async with (
            served.open_graph(run_id, run_tokens, user_id, off) as graph,
            anyio.create_task_group(),
        ):
            yield graph

    with pytest.raises(type(error)):
        async with aclosing(
            agent_events(
                served.model_copy(update={"open_graph": open_graph}),
                RunAgentInput(
                    thread_id=str(uuid4()),
                    run_id=str(uuid4()),
                    state={},
                    messages=[UserMessage(id=str(uuid4()), content="Kamal.")],
                    tools=[],
                    context=[],
                    forwarded_props={},
                ),
                uuid4(),
                KeptUsage(SpendSettings()),
                SharedState(),
                False,
                False,
                None,
                {},
            )
        ) as events:
            async for _ in events:
                raise error


async def test_a_run_after_one_that_stopped_partway_first_sends_the_saved_notes():
    served = _served()
    thread = str(uuid4())

    await _run(served, thread, "Kamal.")
    failed = await _run(served, thread, "Fail.")
    events = await _run(served, thread, "Pods.")

    assert failed[-1]["type"] == "RUN_ERROR"
    assert _states(events)[0] == {
        "type": "STATE_SNAPSHOT",
        "snapshot": {"notes": {"kamal.md": ["Kamal."]}},
    }


async def test_a_resumed_run_first_sends_the_saved_notes():
    served = _served()
    thread = str(uuid4())
    run_id = str(uuid4())

    await _run(served, thread, "Kamal.")
    await _run(served, thread, "Fail.", run_id)
    events = await _run(served, thread, "Fail.", run_id, resumed=True)

    assert events[0] == {"type": "CUSTOM", "name": "run_resumed"}
    assert _states(events)[0] == {
        "type": "STATE_SNAPSHOT",
        "snapshot": {"notes": {"kamal.md": ["Kamal."]}},
    }


async def test_a_run_answering_an_interrupt_sends_no_saved_notes_first():
    served = _served()
    thread = str(uuid4())

    await _run(served, thread, "Kamal.")
    asked = await _run(served, thread, "Ask.")
    events = await _run(
        served, thread, "", answer=asked[-1]["outcome"]["interrupts"][0]["id"]
    )

    assert _states(asked)[-1] == {
        "type": "STATE_SNAPSHOT",
        "snapshot": {"notes": {"kamal.md": ["Ask."]}},
    }
    assert events[-1]["type"] == "RUN_FINISHED"
    assert _states(events) == []


async def test_a_run_that_stops_after_its_save_keeps_its_notes_as_the_saved_ones():
    served = _served()
    thread = str(uuid4())
    shared = SharedState()

    await _run(served, thread, "Kamal.")
    stopped = await _run(served, thread, "Stop.", shared=shared)
    events = await _run(served, thread, "Pods.")

    assert stopped[-1]["type"] == "RUN_ERROR"
    assert shared.saved == {"notes": {"kamal.md": ["Stop."]}}
    assert _states(events)[0] == {
        "type": "STATE_SNAPSHOT",
        "snapshot": {"notes": {"kamal.md": ["Stop."]}},
    }


async def test_a_resumed_run_whose_turn_had_finished_first_sends_the_saved_notes():
    served = _served()
    thread = str(uuid4())
    run_id = str(uuid4())

    await _run(served, thread, "Kamal.", run_id)
    events = await _run(served, thread, "Kamal.", run_id, resumed=True)

    assert events[0] == {"type": "CUSTOM", "name": "run_resumed"}
    assert _states(events) == [
        {"type": "STATE_SNAPSHOT", "snapshot": {"notes": {"kamal.md": ["Kamal."]}}}
    ]
    assert events[-1]["type"] == "RUN_FINISHED"
