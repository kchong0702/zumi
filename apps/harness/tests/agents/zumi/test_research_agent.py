from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from langgraph.graph.state import CompiledStateGraph

from src.agents.zumi.tools import research_agent_tool


class SilentGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        for state in ():
            yield state


@asynccontextmanager
async def _silent() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, SilentGraph())


async def test_a_research_agent_that_streams_nothing_gives_a_fixed_answer():
    answer = await research_agent_tool(_silent).ainvoke({"task": "What is Kamal?"})

    assert answer == "The research agent gave no answer."
