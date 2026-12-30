from typing import Any, NotRequired, override
from uuid import uuid4

from ag_ui_langgraph import CustomEventNames
from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    before_agent,
    hook_config,
)
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.runtime import Runtime

from src.agents.enums import Mode

RESEARCH_OFF = (
    "Research is switched off, so I can't do this. You can turn it on in Capabilities."
)
"""The answer to a turn that needs the research agent while the user has it off"""


class ZumiResearchOffState(AgentState):
    mode: NotRequired[Mode]
    """How the user asked for the turn's message to be answered"""


class ResearchOffState(AgentState):
    refresh: NotRequired[str | None]
    """The source a refresh run refreshes, by its id, none in a research call"""


@before_agent(state_schema=ZumiResearchOffState, can_jump_to=["end"])
async def research_modes_off(
    state: ZumiResearchOffState, runtime: Runtime
) -> dict[str, Any] | None:
    """Ends Zumi's research and deep research mode turns with RESEARCH_OFF"""
    if state.get("mode", Mode.normal) == Mode.normal:
        return None
    answer = AIMessage(RESEARCH_OFF, id=str(uuid4()))
    await adispatch_custom_event(
        CustomEventNames.ManuallyEmitMessage,
        {"message_id": answer.id, "message": answer.text},
    )
    return {"messages": [answer], "jump_to": "end"}


class ResearchOffMiddleware(AgentMiddleware[ResearchOffState]):
    """Ends the research agent's turns, but not a refresh run, with RESEARCH_OFF"""

    state_schema = ResearchOffState

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_agent(
        self, state: ResearchOffState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends a new turn"""
        if state.get("refresh") is not None:
            return None
        return {
            "messages": [AIMessage(RESEARCH_OFF)],
            "answered_in_code": True,
            "jump_to": "end",
        }

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_model(
        self, state: ResearchOffState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends a turn in which the user just answered a deep research plan"""
        last = state["messages"][-1]
        if not isinstance(last, ToolMessage) or last.name != "write_research_plan":
            return None
        return {
            "messages": [AIMessage(RESEARCH_OFF)],
            "answered_in_code": True,
            "research_plan": None,
            "jump_to": "end",
        }
