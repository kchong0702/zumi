from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import NotRequired
from uuid import uuid4

from ag_ui.core import RunAgentInput, UserMessage
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from src.app.agui import ServedAgent
from src.app.agui.events import _agent_events, _SharedState
from src.app.agui.usage import RunUsage

Event = dict[str, object]


class NotesState(MessagesState):
    notes: NotRequired[dict[str, list[str] | None]]


def _write(state: NotesState) -> dict[str, object]:
    return {"notes": {"kamal.md": [state["messages"][-1].text]}}


def _save(state: NotesState) -> dict[str, object]:
    if state["messages"][-1].text == "Fail.":
        raise RuntimeError("The save failed")
    if state["messages"][-1].text == "Ask.":
        interrupt("Save the note?")
    return {"messages": [AIMessage("Saved.")]}


def _served() -> ServedAgent:
    """An agent sharing notes that writes the message's text as its note, then saves
    it, failing on Fail. and asking first on Ask."""
    graph = (
        StateGraph(NotesState)
        .add_node(_write)
        .add_node(_save)
        .add_edge(START, "_write")
        .add_edge("_write", "_save")
        .compile(checkpointer=InMemorySaver())
        .with_config(recursion_limit=10)
    )

    @asynccontextmanager
    async def open_graph(*_: object) -> AsyncIterator[CompiledStateGraph]:
        yield graph

    return ServedAgent(
        name="notes",
        model_provider="openai",
        shared_state=("notes",),
        open_graph=open_graph,
    )


async def _run(
    served: ServedAgent,
    thread: str,
    text: str,
    run_id: str | None = None,
    resumed: bool = False,
    answer: str | None = None,
) -> list[Event]:
    """The events after RUN_STARTED of a run of text on thread, or of answer to the
    thread's interrupt"""
    turn = RunAgentInput(
        thread_id=thread,
        run_id=run_id or str(uuid4()),
        state={},
        messages=[]
        if answer
        else [UserMessage(id=run_id or str(uuid4()), content=text)],
        tools=[],
        context=[],
        forwarded_props={"command": {"resume": answer}} if answer else {},
    )
    return [
        event.model_dump(mode="json", by_alias=True, exclude_none=True)
        async for event in _agent_events(
            served,
            turn,
            uuid4(),
            RunUsage("notes", "openai"),
            _SharedState(),
            resumed,
            None,
            None,
        )
    ]


def _states(events: list[Event]) -> list[Event]:
    return [
        event for event in events if event["type"] in ("STATE_SNAPSHOT", "STATE_DELTA")
    ]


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
    events = await _run(served, thread, "", answer='"Yes."')

    assert _states(asked)[-1] == {
        "type": "STATE_SNAPSHOT",
        "snapshot": {"notes": {"kamal.md": ["Ask."]}},
    }
    assert events[-1]["type"] == "RUN_FINISHED"
    assert _states(events) == [
        {"type": "STATE_SNAPSHOT", "snapshot": {"notes": {"kamal.md": ["Ask."]}}}
    ]
