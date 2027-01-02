from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from string import Template
from typing import NotRequired

from langchain.agents.middleware import (
    AgentState,
    ModelRequest,
    ModelResponse,
    wrap_model_call,
)
from langchain_core.messages import SystemMessage
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.prompt import read_prompt


class EarlierAnswerState(AgentState):
    answer_to_save: NotRequired[str | None]
    """An earlier answer of the agent's that the user asked to save as a note with the
    app's Save to wiki action, none otherwise"""


@cache
def _save_prompt() -> Template:
    """What the model is told when the user asks to save an earlier answer"""
    return Template(
        read_prompt(
            Path(__file__).parents[1]
            / "prompts/middlewares/tell_earlier_answer_save.md"
        )
    )


@wrap_model_call(state_schema=EarlierAnswerState)
async def tell_earlier_answer(
    request: ModelRequest,
    handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
) -> ModelResponse:
    """Adds the earlier answer the user asked to save to the system prompt, inside
    <answer untrusted>"""
    answer = request.state.get("answer_to_save")
    if answer is None:
        return await handler(request)
    told = _save_prompt().substitute(
        answer=AGENT_TRUST.wrap_untrusted("answer", answer, Origin.AI)
    )
    return await handler(
        request.override(
            system_message=SystemMessage(
                content_blocks=[
                    *request.system_message.content_blocks,
                    {"type": "text", "text": f"\n\n{told}"},
                ]
            )
        )
    )
