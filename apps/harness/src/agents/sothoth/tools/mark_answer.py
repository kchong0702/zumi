from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path
from string import Template

from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, ConfigDict
from z0_guardrail import HELPER_TRUST, Origin

from src.agents.prompt import read_prompt
from src.features.quizzes.enums import QuestionFormat
from src.features.quizzes.errors import QuizAnswersInvalid
from src.features.quizzes.quizzes import Answer, Mark, mark_choice
from src.features.quizzes.schemas import QuizRead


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
    model: Callable[[], BaseChatModel],
    question: str,
    reference: str,
    answer: str,
    counter: AsyncCallbackHandler | None = None,
) -> AnswerMark:
    """Whether answer to question agrees with reference, as a new chat model from model
    judges, its call reported to counter"""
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
            config={
                "callbacks": None if counter is None else [counter],
                "metadata": {"lc_source": "quiz", **internal_call_metadata()},
            },
        )
    )
    return AnswerMark.model_validate(mark)


async def mark_answers(
    model: Callable[[], BaseChatModel],
    quiz: QuizRead,
    answers: Sequence[Answer],
    counter: AsyncCallbackHandler | None = None,
) -> list[Mark]:
    """Each of answers to quiz marked, a choice by code and an open one by a new chat
    model from model, reported to counter; raises when one doesn't fit its question"""
    marks: list[Mark] = []
    for answer in answers:
        number = answer.question
        question = quiz.questions[number - 1]
        if question.format == QuestionFormat.multiple_choice:
            marks.append(mark_choice(number, question, answer))
            continue
        if answer.text is None or not answer.text.strip():
            raise QuizAnswersInvalid(f"Answer {number} must be in the user's words.")
        judged = await mark_answer(
            model, question.question, question.reference_answer, answer.text, counter
        )
        marks.append(
            Mark(
                question=number,
                right=judged.right,
                reason=judged.reason
                if judged.right
                else f"{judged.reason} The right answer is “{question.reference_answer}”",
            )
        )
    return marks
