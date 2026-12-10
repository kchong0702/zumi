from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from typing import NotRequired

from langchain.agents.middleware import (
    AgentState,
    ModelRequest,
    ModelResponse,
    wrap_model_call,
)
from langchain_core.messages import SystemMessage

from src.agents.prompt import read_prompt


class DeepResearchState(AgentState):
    deep_research: NotRequired[bool]
    """Whether the user asked for deep research, which the agent must then do"""


@cache
def _deep_research_prompt() -> str:
    """What the model is told when the user asked for deep research"""
    return read_prompt(Path(__file__).with_suffix(".md"))


@wrap_model_call(state_schema=DeepResearchState)
async def require_deep_research(
    request: ModelRequest,
    handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
) -> ModelResponse:
    """Tells the model to research deeply when the user asked for deep research"""
    if not request.state.get("deep_research"):
        return await handler(request)
    return await handler(
        request.override(
            system_message=SystemMessage(
                content_blocks=[
                    *request.system_message.content_blocks,
                    {"type": "text", "text": f"\n\n{_deep_research_prompt()}"},
                ]
            )
        )
    )
