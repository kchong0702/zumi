from collections.abc import Awaitable, Callable
from decimal import Decimal
from functools import cache
from pathlib import Path
from string import Template
from typing import Any, override

from babel.numbers import format_currency
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langgraph.runtime import Runtime

from src.agents.enums import Mode
from src.agents.prompt import read_prompt
from src.agents.zumi.middlewares.research_mode_middleware import ModeState
from src.core.config import SpendSettings


@cache
def _stop_prompt() -> Template:
    """What Zumi is told once its run reached the user's cost limit"""
    return Template(
        read_prompt(
            Path(__file__).parents[1] / "prompts/middlewares/run_limit_middleware.md"
        )
    )


class RunLimitMiddleware(AgentMiddleware[ModeState]):
    state_schema = ModeState

    def __init__(
        self, spend: SpendSettings, run_spent: Callable[[], Awaitable[Decimal]]
    ) -> None:
        """Has Zumi answer with what it has once its run's cost, what run_spent says,
        reaches run_limit"""
        super().__init__()
        self._spend = spend
        self._run_spent = run_spent

    async def _reached(self, state: ModeState) -> bool:
        """Whether the run reached its limit, never in the research modes, where Zumi
        only hands the message over and the research agent keeps to the limit"""
        return (
            state.get("mode", Mode.normal) == Mode.normal
            and await self._run_spent() >= self._spend.run_limit
        )

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Tells Zumi to answer, with no tool and no skill, once over the limit"""
        if not await self._reached(request.state):
            return await handler(request)
        prompt = _stop_prompt().substitute(
            limit=format_currency(
                self._spend.run_limit, self._spend.currency, locale="en_US"
            )
        )
        return await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        {"type": "text", "text": f"\n\n{prompt}"},
                    ]
                ),
                tools=[],
                state={**request.state, "skills_metadata": []},
            )
        )

    @override
    async def aafter_model(
        self, state: ModeState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Fails every tool call of a model call that ended over the limit"""
        last = state["messages"][-1]
        if not isinstance(last, AIMessage) or not await self._reached(state):
            return None
        return {
            "messages": [
                ToolMessage(
                    "This run reached the user's cost limit for one run, so this tool "
                    "didn't run. Answer from what you have.",
                    name=call["name"],
                    tool_call_id=call["id"],
                    status="error",
                )
                for call in last.tool_calls
            ]
        }
