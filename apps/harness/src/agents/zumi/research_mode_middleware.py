from typing import Any, NotRequired, override

from ag_ui_langgraph import CustomEventNames
from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from src.agents.enums import Mode
from src.agents.zumi.tools import OpenResearchAgent, run_research_agent


class ModeState(AgentState):
    mode: NotRequired[Mode]
    """How the user asked for the turn's message to be answered"""

    notes: NotRequired[dict[str, list[str] | None]]
    """The wiki pages the last research mode turn's research call wrote, sentence by
    sentence"""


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
        """Outside normal mode, adds the research agent's answer to the turn's message
        to the thread, under the id it was sent with, and ends the turn before Zumi's
        model sees it; sends and keeps the research call's notes as they change, none
        when it has no wiki"""
        mode = state.get("mode", Mode.normal)
        if mode == Mode.normal:
            return None
        message = next(
            message
            for message in reversed(state["messages"])
            if isinstance(message, HumanMessage)
        )
        notes = None
        answer = AIMessage("The research agent gave no answer.")
        async for research in run_research_agent(
            self._open_research_agent, message.text, deep=mode == Mode.deep_research
        ):
            if research.get("notes", notes) != notes:
                notes = research["notes"]
                await adispatch_custom_event(
                    CustomEventNames.ManuallyEmitState, {"notes": notes}
                )
            answer = research["messages"][-1]
        return {
            "messages": [AIMessage(answer.text, id=answer.id, name="research-agent")],
            "notes": {} if notes is None else notes,
            "jump_to": "end",
        }
