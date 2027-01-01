from collections.abc import Callable, Sequence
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
def _section_prompt() -> Template:
    """What the writer is asked to write a section with"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/tools/write_note_section.md")
    )


async def write_note_section(
    model: Callable[[], BaseChatModel],
    plan: str,
    heading: str,
    brief: str,
    note: str,
    lines: Sequence[tuple[str, int, str]],
    max_cited_lines: int,
) -> str | None:
    """The text of the section headed heading, written by a new chat model from model
    from the note so far and lines, each a snapshot id, line number and line; none when
    the model call failed or its reply is empty or cut off"""
    try:
        reply = await model().ainvoke(
            [
                HumanMessage(
                    _section_prompt().substitute(
                        plan=plan,
                        heading=heading,
                        brief=brief,
                        note=HELPER_TRUST.wrap_untrusted("note", note, Origin.OUTSIDE),
                        lines=HELPER_TRUST.wrap_untrusted(
                            "lines",
                            "\n".join(
                                f"[{source_id}:{number}] {line}"
                                for source_id, number, line in lines
                            ),
                            Origin.OUTSIDE,
                        ),
                        max_cited_lines=max_cited_lines,
                    )
                )
            ],
            config={
                "metadata": {"lc_source": "note_writer", **internal_call_metadata()}
            },
        )
    except (ValueError, OpenAIError, AnthropicError, httpx.HTTPError):
        structlog.stdlib.get_logger().exception("a note section couldn't be written")
        return None
    if (
        not reply.text.strip()
        or reply.response_metadata.get("normalized_finish_reason") != "stop"
    ):
        structlog.stdlib.get_logger().warning(
            "the writer's section was empty or cut off",
            finish_reason=reply.response_metadata.get("normalized_finish_reason"),
        )
        return None
    return reply.text.strip()
