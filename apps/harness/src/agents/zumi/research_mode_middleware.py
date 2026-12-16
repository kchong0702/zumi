from functools import cache
from pathlib import Path
from typing import Annotated, Any, NotRequired, override
from uuid import UUID, uuid4

from ag_ui_langgraph import CustomEventNames
from deepagents.middleware.async_subagents import AsyncSubAgentState
from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain.agents.middleware.types import PrivateStateAttr
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage, HumanMessage, get_notification_metadata
from langgraph.channels.untracked_value import UntrackedValue
from langgraph.config import get_config
from langgraph.errors import GraphBubbleUp
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.enums import Mode
from src.agents.prompt import read_prompt
from src.agents.zumi.async_tasks import StartRun, start_research_task
from src.agents.zumi.errors import ResearchAgentFailed
from src.agents.zumi.tools import (
    OpenResearchAgent,
    run_research_agent,
    written_quizzes,
)
from src.infrastructure.sources import links


@cache
def deep_research_started() -> str:
    """Zumi's answer to a deep research message once the task started"""
    return read_prompt(Path(__file__).with_name("deep_research_started.md"))


class ModeState(AsyncSubAgentState):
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

    answer_to_save: NotRequired[str | None]
    """An earlier answer of the research agent's that the user asked to save as a note
    with the app's Save to wiki action, none otherwise"""

    research_error: NotRequired[Annotated[Exception, UntrackedValue, PrivateStateAttr]]
    """The error this run's research call failed with, never checkpointed"""


class ResearchModeMiddleware(AgentMiddleware[ModeState]):
    state_schema = ModeState

    def __init__(
        self,
        open_research_agent: OpenResearchAgent,
        engine: AsyncEngine,
        start_run: StartRun,
    ) -> None:
        """Sends the turn's message straight to the research agent in research mode,
        and starts it as a background task in deep research mode"""
        super().__init__()
        self._open_research_agent = open_research_agent
        self._engine = engine
        self._start_run = start_run

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_agent(
        self, state: ModeState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Notes the links in the turn's message, which the user gave, with those of the
        thread's earlier ones; outside normal mode, ends the turn before Zumi's model
        sees it: in deep research mode once the deep research task started; in research
        mode after adding each quiz the research agent wrote and its answer to the turn's
        message, given those links, the answer to save and the thread's last answer
        when the research agent gave it, to the thread, the answer under the id it was
        sent with and last, sending and keeping the research call's notes and saved
        notes as they change, none when it has no wiki, and when the call fails keeping
        the last saved notes it sent as both and ending the turn without an answer"""
        message = next(
            message
            for message in reversed(state["messages"])
            if isinstance(message, HumanMessage)
        )
        pasted = sorted(
            {
                *state.get("pasted_links", ()),
                *(
                    links(message.text)
                    if get_notification_metadata(message) is None
                    else ()
                ),
            }
        )
        mode = state.get("mode", Mode.normal)
        if mode == Mode.normal:
            return {"pasted_links": pasted}
        if mode == Mode.deep_research:
            task = await start_research_task(
                self._engine,
                self._start_run,
                UUID(get_config()["configurable"]["thread_id"]),
                message.text,
                pasted,
                get_config()["metadata"]["run_id"],
            )
            answer = AIMessage(deep_research_started(), id=str(uuid4()))
            await adispatch_custom_event(
                CustomEventNames.ManuallyEmitMessage,
                {"message_id": answer.id, "message": answer.text},
            )
            return {
                "async_tasks": {task["task_id"]: task},
                "messages": [answer],
                "pasted_links": pasted,
                "jump_to": "end",
            }
        last = next(
            (
                message
                for message in reversed(state["messages"])
                if isinstance(message, AIMessage)
            ),
            None,
        )
        shared: dict[str, Any] = {}
        answer = AIMessage("The research agent gave no answer.")
        quizzes: list[str] = []
        try:
            async for research in run_research_agent(
                self._open_research_agent,
                message.text,
                pasted_links=pasted,
                answer_to_save=state.get("answer_to_save"),
                last_answer=None
                if last is None or last.name != "research-agent"
                else last.text,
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
                quizzes = written_quizzes(research["messages"])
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
            "messages": [
                *(AIMessage(quiz, name="research-agent") for quiz in quizzes),
                AIMessage(answer.text, id=answer.id, name="research-agent"),
            ],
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
