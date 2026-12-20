from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from langgraph.store.base import BaseStore
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.memory import MemoryStore
from src.core.config import LearnerSettings
from src.features.quizzes.enums import QuestionFormat
from src.features.quizzes.errors import (
    QuizAlreadyMarked,
    QuizAnswersInvalid,
    QuizNotFound,
)
from src.features.quizzes.learner_model import record_quiz
from src.features.quizzes.repository import create_quiz_responses, get_quiz
from src.features.quizzes.schemas import QuizQuestionWrite, QuizResponseWrite, QuizWrite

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

    text: str | None = Field(default=None, max_length=8_000)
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


async def find_quiz(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, quiz_id: str
) -> QuizWrite:
    """The user's quiz quiz_id; raises when there is none"""
    try:
        parsed = UUID(quiz_id)
    except ValueError as error:
        raise QuizNotFound(quiz_id) from error
    quiz = await get_quiz(sessions, user_id, parsed)
    if quiz is None:
        raise QuizNotFound(quiz_id)
    return quiz


def mark_choice(number: int, question: QuizQuestionWrite, answer: Answer) -> Mark:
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
        else f"The right answer is “{question.options[right - 1].text}”.",
    )


def answers_by_question(quiz: QuizWrite, answers: Sequence[Answer]) -> list[Answer]:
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
    sessions: async_sessionmaker[AsyncSession],
    store: BaseStore,
    user_id: UUID,
    quiz: QuizWrite,
    answers: Sequence[Answer],
    marks: Sequence[Mark],
    at: datetime,
    pass_share: float,
    settings: LearnerSettings,
    memory: MemoryStore | None,
) -> bool:
    """Keeps the quiz's answers, in question order, with their marks and records it in
    the learner model as passed when at least pass_share of its answers were right;
    whether it passed. Raises when its answers were marked before"""
    right = await create_quiz_responses(
        sessions,
        quiz.id,
        [
            QuizResponseWrite(
                question_number=mark.question,
                option_number=answer.choice
                if question.format == QuestionFormat.multiple_choice
                else None,
                text=None
                if question.format == QuestionFormat.multiple_choice
                else answer.text or "",
                correct=mark.right,
                reason=mark.reason,
            )
            for question, answer, mark in zip(
                quiz.questions, answers, marks, strict=True
            )
        ],
    )
    if right is None:
        raise QuizAlreadyMarked(quiz.id.hex)
    passed = right >= pass_share * len(marks)
    await record_quiz(store, user_id, quiz.topic, passed, at, settings, memory)
    return passed
