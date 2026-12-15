from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from langgraph.store.base import BaseStore
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.learner.errors import (
    QuizAlreadyMarked,
    QuizAnswersInvalid,
    QuizNotFound,
)
from src.agents.learner.learner_model import record_quiz
from src.agents.memory import MemoryStore
from src.core.config import LearnerSettings
from src.infrastructure.persistence import create_quiz_answer

WRITE_QUIZ = "write_quiz"
"""The name of the tool that writes a quiz, whose arguments hold its answers"""


class Option(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    text: str
    """The option as the user sees it"""

    correct: bool
    """Whether it is the right answer"""


class ChoiceQuestion(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["choice"]
    """A question the user answers by picking one option, marked by code"""

    question: str
    """The question"""

    options: list[Option] = Field(min_length=2)
    """The options, exactly one of them correct"""

    citations: str
    """The source lines that answer it, as [src_<id>:<line>] citations"""


class OpenQuestion(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["open"]
    """A question the user answers in their own words, marked by a model"""

    question: str
    """The question"""

    reference_answer: str
    """The answer a right one must agree with"""

    citations: str
    """The source lines that answer it, as [src_<id>:<line>] citations"""


Question = Annotated[ChoiceQuestion | OpenQuestion, Field(discriminator="kind")]


class Answer(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    question: int = Field(ge=1)
    """The question's number, from 1"""

    choice: int | None = Field(default=None, ge=1)
    """The option picked, numbered from 1, for a choice question"""

    text: str | None = None
    """The answer in the user's words, for an open question"""


class Mark(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    question: int
    """The question's number, from 1"""

    right: bool
    """Whether the answer was right"""

    reason: str
    """Why, with the right answer when it was wrong"""


class Quiz(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The quiz's id"""

    topic: str
    """The topic it tests, which its result goes to"""

    check: bool
    """Whether it is a check question at the end of an answer"""

    questions: tuple[Question, ...]
    """Its questions, numbered from 1"""


def sound_failures(questions: Sequence[Question], check: bool) -> list[str]:
    """Why questions don't make a sound quiz: a choice question needs exactly one
    correct option and no repeated options, and a check is one choice question"""
    failures = [
        f"Question {number} has {sum(option.correct for option in question.options)} "
        "correct options; give it exactly one."
        for number, question in enumerate(questions, 1)
        if isinstance(question, ChoiceQuestion)
        and sum(option.correct for option in question.options) != 1
    ] + [
        f"Question {number} repeats an option; make every option different."
        for number, question in enumerate(questions, 1)
        if isinstance(question, ChoiceQuestion)
        and len({option.text.strip().casefold() for option in question.options})
        < len(question.options)
    ]
    if check and (len(questions) != 1 or not isinstance(questions[0], ChoiceQuestion)):
        failures.append("A check is one choice question.")
    return failures


def _namespace(user_id: UUID) -> tuple[str, ...]:
    """The store namespace that holds the user's quizzes"""
    return ("quizzes", str(user_id))


async def save_quiz(store: BaseStore, user_id: UUID, quiz: Quiz) -> None:
    """Keeps quiz among the user's quizzes"""
    await store.aput(_namespace(user_id), quiz.id, quiz.model_dump(mode="json"))


async def get_quiz(store: BaseStore, user_id: UUID, quiz_id: str) -> Quiz:
    """The user's quiz quiz_id; raises when there is none"""
    item = await store.aget(_namespace(user_id), quiz_id)
    if item is None:
        raise QuizNotFound(quiz_id)
    return Quiz.model_validate(item.value)


def mark_choice(number: int, question: ChoiceQuestion, answer: Answer) -> Mark:
    """Whether answer picks question's correct option"""
    if answer.choice is None or answer.choice > len(question.options):
        raise QuizAnswersInvalid(
            f"Answer {number} must pick one of {len(question.options)} options."
        )
    right = next(
        index for index, option in enumerate(question.options, 1) if option.correct
    )
    return Mark(
        question=number,
        right=answer.choice == right,
        reason="Right."
        if answer.choice == right
        else f"The right option is {right}: {question.options[right - 1].text}",
    )


def answers_by_question(quiz: Quiz, answers: Sequence[Answer]) -> list[Answer]:
    """answers in the quiz's question order; raises unless each question has one"""
    if sorted(answer.question for answer in answers) != list(
        range(1, len(quiz.questions) + 1)
    ):
        raise QuizAnswersInvalid(
            f"Give one answer to each of the {len(quiz.questions)} questions, "
            "numbered from 1."
        )
    return sorted(answers, key=lambda answer: answer.question)


async def record_marks(
    engine: AsyncEngine,
    store: BaseStore,
    user_id: UUID,
    quiz: Quiz,
    marks: Sequence[Mark],
    at: datetime,
    pass_share: float,
    settings: LearnerSettings,
    memory: MemoryStore | None,
) -> bool:
    """Keeps the quiz's marks and records it in the learner model as passed when at
    least pass_share of its answers were right; whether it passed. Raises when its
    answers were marked before"""
    if not await create_quiz_answer(
        engine, user_id, quiz.id, [mark.model_dump(mode="json") for mark in marks]
    ):
        raise QuizAlreadyMarked(quiz.id)
    passed = sum(mark.right for mark in marks) >= pass_share * len(marks)
    await record_quiz(store, user_id, quiz.topic, passed, at, settings, memory)
    return passed
