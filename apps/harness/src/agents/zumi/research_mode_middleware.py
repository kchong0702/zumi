from typing import Annotated, Any, NotRequired, override

from ag_ui_langgraph import CustomEventNames
from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain.agents.middleware.types import PrivateStateAttr
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.channels.untracked_value import UntrackedValue
from langgraph.errors import GraphBubbleUp
from langgraph.runtime import Runtime

from src.agents.enums import Mode
from src.agents.zumi.errors import ResearchAgentFailed
from src.agents.zumi.tools import OpenResearchAgent, run_research_agent
from src.infrastructure.sources import links


class ModeState(AgentState):
    mode: NotRequired[Mode]
    """How the user asked for the turn's message to be answered"""

    pasted_links: NotRequired[list[str]]
    """The canonical addresses of the links and uploaded files' references in the
    thread's messages from the user"""

    notes: NotRequired[dict[str, list[str] | None]]
    """The wiki pages the last research mode turn's research call wrote, sentence by
    sentence"""

    saved_notes: NotRequired[dict[str, list[str] | None]]
    """The notes as the last research mode turn's research call saved them"""

    research_error: NotRequired[Annotated[Exception, UntrackedValue, PrivateStateAttr]]
    """The error this run's research call failed with, never checkpointed"""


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
        """Notes the links in the turn's message, which the user gave, with those of the
        thread's earlier ones; outside normal mode, adds the research agent's answer to
        the turn's message, given those links, to the thread, under the id it was sent
        with, and ends the turn before Zumi's model sees it; sends and keeps the
        research call's notes and saved notes as they change, none when it has no wiki,
        and when the call fails keeps the last saved notes it sent as both and ends the
        turn without an answer"""
        message = next(
            message
            for message in reversed(state["messages"])
            if isinstance(message, HumanMessage)
        )
        pasted = sorted({*state.get("pasted_links", ()), *links(message.text)})
        mode = state.get("mode", Mode.normal)
        if mode == Mode.normal:
            return {"pasted_links": pasted}
        shared: dict[str, Any] = {}
        answer = AIMessage("The research agent gave no answer.")
        try:
            async for research in run_research_agent(
                self._open_research_agent,
                message.text,
                deep=mode == Mode.deep_research,
                pasted_links=pasted,
            ):
                latest = {
                    key: research[key]
                    for key in ("notes", "saved_notes")
                    if key in research
                }
                if latest != shared:
                    shared = latest
                    await adispatch_custom_event(
                        CustomEventNames.ManuallyEmitState, shared
                    )
                answer = research["messages"][-1]
        except GraphBubbleUp:
            raise
        except Exception as error:
            return {
                **{
                    key: shared["saved_notes"]
                    for key in ("notes", "saved_notes")
                    if "saved_notes" in shared
                },
                "pasted_links": pasted,
                "research_error": error,
                "jump_to": "end",
            }
        return {
            "messages": [AIMessage(answer.text, id=answer.id, name="research-agent")],
            "notes": shared.get("notes", {}),
            "saved_notes": shared.get("saved_notes", {}),
            "pasted_links": pasted,
            "jump_to": "end",
        }

    @override
    async def aafter_agent(
        self, state: ModeState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Raises the error a research mode turn's research call failed with, or
        ResearchAgentFailed in a run taken over that no longer holds it"""
        if state.get("mode", Mode.normal) != Mode.normal and isinstance(
            state["messages"][-1], HumanMessage
        ):
            raise state.get("research_error") or ResearchAgentFailed()
        return None
