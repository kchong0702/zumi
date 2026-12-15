from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableLambda
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from src.agents.enums import Mode
from src.agents.zumi.research_mode_middleware import ModeState, ResearchModeMiddleware
from tests.agents.zumi.test_research_agent import _silent


async def test_a_research_turn_whose_research_agent_streams_nothing_gives_a_fixed_answer():
    update = await ResearchModeMiddleware(_silent).abefore_agent(
        {"messages": [HumanMessage("What is Kamal?")], "mode": Mode.research},
        cast(Runtime, None),
    )

    assert update is not None
    assert [message.text for message in update["messages"]] == [
        "The research agent gave no answer."
    ]
    assert update["notes"] == {}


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
        return await ResearchModeMiddleware(_saving).abefore_agent(
            cast(ModeState, state), cast(Runtime, None)
        )

    update = await RunnableLambda(research_turn).ainvoke(
        {"messages": [HumanMessage("What is Kamal?")], "mode": Mode.research}
    )

    assert update is not None
    assert update["notes"] == {"kamal.md": ["Saved."]}
    assert update["saved_notes"] == {"kamal.md": ["Saved."]}
