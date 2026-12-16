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

from src.agents.prompt import read_prompt
from src.agents.untrusted import untrusted


class EarlierAnswerState(AgentState):
    answer_to_save: NotRequired[str | None]
    """An earlier answer of the agent's that the user asked to save as a note with the
    app's Save to wiki action, none otherwise"""

    last_answer: NotRequired[str | None]
    """The agent's last answer in the user's chat with Zumi, which Zumi hands over in
    research mode, none otherwise"""


@cache
def _prompt(name: str) -> Template:
    """What the model is told with an earlier answer, from the prompt file name"""
    return Template(read_prompt(Path(__file__).with_name(f"{name}.md")))


@wrap_model_call(state_schema=EarlierAnswerState)
async def tell_earlier_answer(
    request: ModelRequest,
    handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
) -> ModelResponse:
    """Adds the earlier answer the user asked to save, else the last answer Zumi handed
    over, to the system prompt inside <answer untrusted>"""
    saving = request.state.get("answer_to_save")
    last = request.state.get("last_answer")
    if saving is not None:
        told = _prompt("tell_earlier_answer_save").substitute(
            answer=untrusted("answer", saving)
        )
    elif last is not None:
        told = _prompt("tell_earlier_answer").substitute(
            answer=untrusted("answer", last)
        )
    else:
        return await handler(request)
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
