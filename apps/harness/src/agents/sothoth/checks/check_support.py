from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path
from string import Template
from typing import Literal

from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, ConfigDict
from z0_guardrail import HELPER_TRUST, Origin

from src.agents.prompt import read_prompt


class SupportVerdict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    reason: str
    """Why, in one sentence; for unsupported, what the lines don't say"""

    verdict: Literal["supported", "unsupported", "not_a_claim"]
    """Whether the cited lines say everything the sentence states as fact, or the
    sentence states no fact"""


@cache
def _support_prompt() -> Template:
    """What the model is asked to check a sentence with"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/checks/check_support.md")
    )


async def check_support(
    model: Callable[[], BaseChatModel], claim: str, lines: Sequence[str]
) -> SupportVerdict:
    """Whether lines, the source lines claim cites, support it, as a new chat model
    from model judges"""
    verdict = (
        await model()
        .with_structured_output(SupportVerdict, method="function_calling")
        .ainvoke(
            [
                HumanMessage(
                    _support_prompt().substitute(
                        sentence=HELPER_TRUST.wrap_untrusted(
                            "sentence", claim, Origin.AI
                        ),
                        lines=HELPER_TRUST.wrap_untrusted(
                            "lines", "\n".join(lines), Origin.OUTSIDE
                        ),
                    )
                )
            ],
            config={"metadata": {"lc_source": "citations", **internal_call_metadata()}},
        )
    )
    return SupportVerdict.model_validate(verdict)
