from typing import cast

from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime

from src.agents.enums import Mode
from src.agents.zumi.research_mode_middleware import ResearchModeMiddleware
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
