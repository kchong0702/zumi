from collections.abc import Awaitable, Callable
from functools import cache, partial
from pathlib import Path
from typing import Annotated, Any, NotRequired, override
from uuid import UUID, uuid4

from ag_ui_langgraph import CustomEventNames
from deepagents.middleware.async_subagents import AsyncSubAgentState
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    ToolCallRequest,
    hook_config,
)
from langchain.agents.middleware.types import PrivateStateAttr
from langchain.tools import ToolRuntime
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    get_notification_metadata,
)
from langgraph.channels.untracked_value import UntrackedValue
from langgraph.errors import GraphBubbleUp
from langgraph.runtime import Runtime
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.enums import Mode
from src.agents.prompt import read_prompt
from src.agents.research_off import RESEARCH_OFF
from src.agents.zumi.async_tasks import start_research_task, started_text
from src.agents.zumi.errors import ResearchAgentFailed
from src.agents.zumi.tools import (
    OpenResearchAgent,
    run_research_agent,
    written_quizzes,
)
from src.core.runners.runner import Runner
from src.infrastructure.sources import links

HAND_OFFS = {
    Mode.research: "ask_research_agent",
    Mode.deep_research: "start_async_task",
}
"""The tool Zumi must hand the turn's message over with, by mode"""


@cache
def deep_research_started() -> str:
    """Zumi's answer to a deep research message once the task started"""
    return read_prompt(Path(__file__).with_name("deep_research_started.md"))


class Raised:
    def __init__(self, error: Exception) -> None:
        """Holds error in the state, since LangGraph deep-copies a tool's Command and
        many errors, such as OpenAI's, can't be copied"""
        self.error = error

    def __deepcopy__(self, memo: dict[int, object]) -> "Raised":
        """Itself, keeping the error as raised"""
        return self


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

    research_error: NotRequired[Annotated[Raised, UntrackedValue, PrivateStateAttr]]
    """The error this run's research call failed with, never checkpointed"""

    over_daily_limit: NotRequired[Annotated[bool, UntrackedValue, PrivateStateAttr]]
    """Whether the daily limit ended this run, never checkpointed"""


class ResearchModeMiddleware(AgentMiddleware[ModeState]):
    state_schema = ModeState

    def __init__(
        self,
        open_research_agent: OpenResearchAgent,
        sessions: async_sessionmaker[AsyncSession],
        runner: Runner,
    ) -> None:
        """Has Zumi hand the turn's message to the research agent in research mode and
        to a deep research task in deep research mode, and ends the turn there"""
        super().__init__()
        self._open_research_agent = open_research_agent
        self._sessions = sessions
        self._runner = runner

    @override
    async def abefore_agent(
        self, state: ModeState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Notes the links in the turn's message, which the user gave, with those of the
        thread's earlier ones"""
        message = next(
            message
            for message in reversed(state["messages"])
            if isinstance(message, HumanMessage)
        )
        return {
            "pasted_links": sorted(
                {
                    *state.get("pasted_links", ()),
                    *(
                        links(message.text)
                        if get_notification_metadata(message) is None
                        else ()
                    ),
                }
            )
        }

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_model(
        self, state: ModeState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends a research or deep research mode turn once its hand-off ran"""
        tool = HAND_OFFS.get(state.get("mode", Mode.normal))
        if tool is None:
            return None
        human = max(
            index
            for index, message in enumerate(state["messages"])
            if isinstance(message, HumanMessage)
        )
        if any(
            isinstance(message, ToolMessage) and message.name == tool
            for message in state["messages"][human:]
        ):
            return {"jump_to": "end"}
        return None

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Makes Zumi's model call the mode's hand-off tool outside normal mode, and
        hands the user's own message to the research agent without calling it when
        they save an answer"""
        mode = request.state.get("mode", Mode.normal)
        tool = HAND_OFFS.get(mode)
        if tool is None:
            return await handler(request)
        if mode == Mode.research and request.state.get("answer_to_save") is not None:
            message = next(
                message
                for message in reversed(request.state["messages"])
                if isinstance(message, HumanMessage)
            )
            return ModelResponse(
                result=[
                    AIMessage(
                        "",
                        tool_calls=[
                            {
                                "name": tool,
                                "args": {"task": message.text},
                                "id": f"call_{uuid4().hex}",
                            }
                        ],
                    )
                ]
            )
        return await handler(request.override(tool_choice=tool))

    async def _research(self, state: ModeState, call_id: str, task: str) -> Command:
        """Research mode's ask_research_agent: adds the call's result, each quiz the
        research agent wrote and its answer, under the id it was sent with and last, to
        the thread, given the links the user gave and the answer to save, sending and
        keeping the call's notes and saved notes as they change, none when it has no
        wiki; when the call fails, adds the error and keeps the last saved notes it sent
        as both and the error for the run"""
        shared: dict[str, Any] = {}
        answer = AIMessage("The research agent gave no answer.")
        quizzes: list[str] = []
        try:
            async with run_research_agent(
                self._open_research_agent,
                task,
                pasted_links=state.get("pasted_links", []),
                answer_to_save=state.get("answer_to_save"),
            ) as states:
                async for research in states:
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
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            f"The research agent failed: {error}",
                            tool_call_id=call_id,
                            status="error",
                        )
                    ],
                    **{
                        key: shared["saved_notes"]
                        for key in ("notes", "saved_notes")
                        if "saved_notes" in shared
                    },
                    "research_error": Raised(error),
                }
            )
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "The research agent answered the user.", tool_call_id=call_id
                    ),
                    *(AIMessage(quiz, name="research-agent") for quiz in quizzes),
                    AIMessage(answer.text, id=answer.id, name="research-agent"),
                ],
                "notes": shared.get("notes", {}),
                "saved_notes": shared.get("saved_notes", {}),
            }
        )

    async def _deep_research(
        self,
        state: ModeState,
        description: str,
        subagent_type: str,
        runtime: ToolRuntime,
    ) -> Command:
        """Deep research mode's start_async_task: starts the research agent on
        description, given the links the user gave, once per run, and adds the call's
        result and Zumi's answer that the task started to the thread"""
        task = await start_research_task(
            self._sessions,
            self._runner,
            UUID(runtime.config["configurable"]["thread_id"]),
            description,
            state.get("pasted_links", []),
            runtime.config["metadata"]["run_id"],
        )
        answer = AIMessage(deep_research_started(), id=str(uuid4()))
        await adispatch_custom_event(
            CustomEventNames.ManuallyEmitMessage,
            {"message_id": answer.id, "message": answer.text},
        )
        return Command(
            update={
                "messages": [
                    ToolMessage(started_text(task), tool_call_id=runtime.tool_call_id),
                    answer,
                ],
                "async_tasks": {task["task_id"]: task},
            }
        )

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        """Runs the mode's hand-off tool call as research or deep research mode does
        outside normal mode"""
        mode = request.state.get("mode", Mode.normal)
        if request.tool is None or HAND_OFFS.get(mode) != request.tool.name:
            return await handler(request)
        return await handler(
            request.override(
                tool=request.tool.model_copy(
                    update={
                        "coroutine": partial(
                            self._research, request.state, request.tool_call["id"]
                        )
                        if mode == Mode.research
                        else partial(self._deep_research, request.state)
                    }
                )
            )
        )

    @override
    async def aafter_agent(
        self, state: ModeState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Raises the error this run's research call failed with, or ResearchAgentFailed,
        when a research mode turn ended without the research agent's answer or a deep
        research mode turn without the task started, unless Research is off or the daily
        limit ended the turn"""
        last = state["messages"][-1]
        if state.get("over_daily_limit") or (
            isinstance(last, AIMessage) and last.text == RESEARCH_OFF
        ):
            return None
        ended = {
            Mode.research: isinstance(last, AIMessage)
            and last.name == "research-agent",
            Mode.deep_research: isinstance(last, AIMessage)
            and last.text == deep_research_started(),
        }
        if not ended.get(state.get("mode", Mode.normal), True):
            raised = state.get("research_error")
            raise ResearchAgentFailed() if raised is None else raised.error
        return None
