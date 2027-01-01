from collections.abc import Callable
from functools import cache
from pathlib import Path
from string import Template

import httpx
import structlog
from anthropic import AnthropicError
from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from openai import OpenAIError
from z0_guardrail import HELPER_TRUST, Origin

from src.agents.prompt import read_prompt


@cache
def _note_prompt() -> Template:
    """What the model is asked to note a page with"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/tools/write_page_note.md")
    )


async def write_page_note(model: Callable[[], BaseChatModel], page: str) -> str | None:
    """A short note on what page covers and states, written by a new chat model from
    model; none when the model call failed or wrote nothing"""
    try:
        reply = await model().ainvoke(
            [
                HumanMessage(
                    _note_prompt().substitute(
                        page=HELPER_TRUST.wrap_untrusted("page", page, Origin.OUTSIDE)
                    )
                )
            ],
            config={"metadata": {"lc_source": "page_note", **internal_call_metadata()}},
        )
    except (ValueError, OpenAIError, AnthropicError, httpx.HTTPError):
        structlog.stdlib.get_logger().exception("a page note couldn't be written")
        return None
    if not reply.text.strip():
        structlog.stdlib.get_logger().warning("a page note came back empty")
        return None
    return reply.text
