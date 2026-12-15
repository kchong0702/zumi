from functools import cache
from pathlib import Path
from typing import Any, NotRequired, override
from uuid import UUID, uuid4

from ag_ui_langgraph import CustomEventNames
from deepagents.middleware.async_subagents import AsyncSubAgentState
from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.config import get_config
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.enums import Mode
from src.agents.prompt import read_prompt
from src.agents.zumi.async_tasks import StartRun, start_research_task
from src.agents.zumi.tools import OpenResearchAgent, run_research_agent


@cache
def deep_research_started() -> str:
    """Zumi's answer to a deep research message once the task started"""
    return read_prompt(Path(__file__).with_name("deep_research_started.md"))


@cache
def _deep_research_busy() -> str:
    """Zumi's answer to a deep research message when the harness has no free worker"""
    return read_prompt(Path(__file__).with_name("deep_research_busy.md"))


class ModeState(AsyncSubAgentState):
    mode: NotRequired[Mode]
    """How the user asked for the turn's message to be answered"""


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
        """Outside normal mode, ends the turn before Zumi's model sees it, with the
        research agent's answer or once the deep research task started"""
        mode = state.get("mode", Mode.normal)
        if mode == Mode.normal:
            return None
        message = next(
            message
            for message in reversed(state["messages"])
            if isinstance(message, HumanMessage)
        )
        if mode == Mode.deep_research:
            task = await start_research_task(
                self._engine,
                self._start_run,
                UUID(get_config()["configurable"]["thread_id"]),
                message.text,
                get_config()["metadata"]["run_id"],
            )
            answer = AIMessage(
                _deep_research_busy() if task is None else deep_research_started(),
                id=str(uuid4()),
            )
            await adispatch_custom_event(
                CustomEventNames.ManuallyEmitMessage,
                {"message_id": answer.id, "message": answer.text},
            )
            return {
                "async_tasks": {} if task is None else {task["task_id"]: task},
                "messages": [answer],
                "jump_to": "end",
            }
        answer = await run_research_agent(self._open_research_agent, message.text)
        return {
            "messages": [AIMessage(answer.text, id=answer.id, name="research-agent")],
            "jump_to": "end",
        }
