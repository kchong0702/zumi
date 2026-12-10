from typing import Any, NotRequired, override
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from src.agents.enums import Mode
from src.agents.zumi.tools import OpenResearchAgent, run_research_agent


class ModeState(AgentState):
    mode: NotRequired[Mode]
    """How the user asked for the turn's message to be answered, from the run's
    forwardedProps"""


class ResearchModeMiddleware(AgentMiddleware[ModeState]):
    state_schema = ModeState

    def __init__(self, open_research_agent: OpenResearchAgent) -> None:
        """Sends the turn's message straight to the research agent in research and
        deep research modes"""
        super().__init__()
        self._open_research_agent = open_research_agent

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_agent(
        self, state: ModeState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Outside normal mode, sends the research agent's answer to the turn's
        message as Zumi's and ends the turn before Zumi's model sees it"""
        mode = state.get("mode", Mode.normal)
        if mode == Mode.normal:
            return None
        message = next(
            message
            for message in reversed(state["messages"])
            if isinstance(message, HumanMessage)
        )
        answer = AIMessage(
            await run_research_agent(
                self._open_research_agent,
                message.text,
                deep=mode == Mode.deep_research,
            ),
            id=str(uuid4()),
        )
        await adispatch_custom_event(
            "manually_emit_message", {"message_id": answer.id, "message": answer.text}
        )
        return {"messages": [answer], "jump_to": "end"}
