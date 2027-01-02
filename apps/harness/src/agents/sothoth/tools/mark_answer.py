from collections.abc import Callable
from functools import cache
from pathlib import Path
from string import Template

from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, ConfigDict
from z0_guardrail import HELPER_TRUST, Origin

from src.agents.prompt import read_prompt


class AnswerMark(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    reason: str
    """Why, in one sentence; when wrong, what the answer misses or gets wrong"""

    right: bool
    """Whether the answer agrees with the reference answer"""


@cache
def _mark_prompt() -> Template:
    """What the model is asked to mark an open answer with"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/tools/mark_answer.md")
    )


async def mark_answer(
    model: Callable[[], BaseChatModel], question: str, reference: str, answer: str
) -> AnswerMark:
    """Whether answer to question agrees with reference, as a new chat model from model
    judges"""
    mark = (
        await model()
        .with_structured_output(AnswerMark, method="function_calling")
        .ainvoke(
            [
                HumanMessage(
                    _mark_prompt().substitute(
                        question=HELPER_TRUST.wrap_untrusted(
                            "question", question, Origin.AI
                        ),
                        reference=HELPER_TRUST.wrap_untrusted(
                            "reference", reference, Origin.AI
                        ),
                        answer=HELPER_TRUST.wrap_untrusted(
                            "answer", answer, Origin.USER
                        ),
                    )
                )
            ],
            config={"metadata": {"lc_source": "quiz", **internal_call_metadata()}},
        )
    )
    return AnswerMark.model_validate(mark)
