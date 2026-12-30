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


class SubjectState(AgentState):
    subject: NotRequired[str | None]
    """The wiki subject folder the chat is about, none outside a subject chat"""

    open_note: NotRequired[str | None]
    """The wiki page the user has open beside the chat, none when there is none"""


@cache
def _subject_prompt() -> Template:
    """What the model is told in a chat about one wiki subject"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/middlewares/tell_subject.md")
    )


@cache
def _open_note_prompt() -> Template:
    """What the model is told when the user has a note open beside the chat"""
    return Template(
        read_prompt(
            Path(__file__).parents[1] / "prompts/middlewares/tell_subject_open_note.md"
        )
    )


@wrap_model_call(state_schema=SubjectState)
async def tell_subject(
    request: ModelRequest,
    handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
) -> ModelResponse:
    """Tells the model which wiki subject the chat is about and which note
    the user has open, in a subject chat"""
    subject = request.state.get("subject")
    if subject is None:
        return await handler(request)
    prompt = _subject_prompt().substitute(subject=subject)
    if open_note := request.state.get("open_note"):
        prompt += f"\n\n{_open_note_prompt().substitute(open_note=open_note)}"
    return await handler(
        request.override(
            system_message=SystemMessage(
                content_blocks=[
                    *request.system_message.content_blocks,
                    {"type": "text", "text": f"\n\n{prompt}"},
                ]
            )
        )
    )
