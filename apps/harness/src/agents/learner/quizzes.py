from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from langgraph.store.base import BaseStore
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.learner.errors import (
    QuizAlreadyMarked,
    QuizAnswersInvalid,
    QuizNotFound,
)
from src.agents.learner.learner_model import Level, record_quiz
from src.agents.memory import MemoryStore
from src.core.config import LearnerSettings
from src.features.quizzes.enums import QuestionFormat, QuizType
from src.features.quizzes.repository import get_quiz, list_quizzes, quiz_responses_kept
from src.features.quizzes.schemas import QuizQuestionWrite, QuizRead, QuizResponseWrite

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


class QuizScore(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    right: int
    """How many of the quiz's answers so far are right"""

    passed: bool | None
    """Whether the quiz passed, none while a question has no answer"""


class ShownAnswer(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    choice: int | None
    """The option picked, numbered from 1, for a choice question"""

    text: str | None
    """The answer in the user's words, for an open question"""

    right: bool
    """Whether the answer was right"""

    reason: str
    """Why, with the right answer when it was wrong"""


class ShownQuestion(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    question: str
    """The question"""

    options: list[str]
    """A choice question's options, numbered from 1, none for an open question"""

    answer: ShownAnswer | None
    """The user's answer as marked, none before they gave one"""


class ShownQuiz(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: UUID
    """The quiz's id"""

    run_id: str | None
    """The run that wrote it"""

    topic: str
    """The topic it tests"""

    check: bool
    """Whether it is one optional question after an answer"""

    questions: list[ShownQuestion]
    """Its questions, numbered from 1, without the right answers"""

    level: Level | None
    """The level its result gave the topic, none until every question is answered"""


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
) -> QuizRead:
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


def answers_by_question(quiz: QuizRead, answers: Sequence[Answer]) -> list[Answer]:
    """answers in the quiz's question order; raises when there are none, two are to one
    question or one is to a question the quiz doesn't have"""
    numbers = {answer.question for answer in answers}
    if not numbers or len(numbers) < len(answers) or max(numbers) > len(quiz.questions):
        raise QuizAnswersInvalid(
            "Give at most one answer to each question, numbered from 1 to "
            f"{len(quiz.questions)}."
        )
    return sorted(answers, key=lambda answer: answer.question)


def _passed(quiz: QuizRead, right: Sequence[bool], pass_share: float) -> bool | None:
    """Whether at least pass_share of the quiz's answers are right, none while a
    question has no answer"""
    if len(right) < len(quiz.questions):
        return None
    return sum(right) >= pass_share * len(right)


async def list_shown_quizzes(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    thread_id: UUID,
    pass_share: float,
) -> list[ShownQuiz]:
    """The quizzes the thread's runs wrote for the user, oldest first, with their marked
    answers and without the right ones"""
    shown = []
    for quiz in await list_quizzes(sessions, user_id, thread_id):
        answers = {
            response.question_number: ShownAnswer(
                choice=response.option_number,
                text=response.text,
                right=response.correct,
                reason=response.reason,
            )
            for response in quiz.responses
        }
        passed = _passed(
            quiz, [response.correct for response in quiz.responses], pass_share
        )
        shown.append(
            ShownQuiz(
                id=quiz.id,
                run_id=quiz.run_id,
                topic=quiz.topic,
                check=quiz.type == QuizType.quick,
                questions=[
                    ShownQuestion(
                        question=question.question,
                        options=[option.text for option in question.options],
                        answer=answers.get(number),
                    )
                    for number, question in enumerate(quiz.questions, 1)
                ],
                level=None if passed is None else Level.known if passed else Level.new,
            )
        )
    return shown


async def record_marks(
    sessions: async_sessionmaker[AsyncSession],
    store: BaseStore,
    user_id: UUID,
    quiz: QuizRead,
    answers: Sequence[Answer],
    marks: Sequence[Mark],
    at: datetime,
    pass_share: float,
    settings: LearnerSettings,
    memory: MemoryStore | None,
) -> QuizScore:
    """Keeps answers with their marks and, once every question has one, records the
    result in the learner model. Raises when a question was answered before"""
    async with quiz_responses_kept(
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
                else answer.text,
                correct=mark.right,
                reason=mark.reason,
            )
            for question, answer, mark in zip(
                (quiz.questions[answer.question - 1] for answer in answers),
                answers,
                marks,
                strict=True,
            )
        ],
    ) as before:
        if any(mark.question in before for mark in marks):
            raise QuizAlreadyMarked(
                quiz.id.hex,
                [
                    number
                    for number in range(1, len(quiz.questions) + 1)
                    if number not in before
                ],
            )
        right = [*before.values(), *(mark.right for mark in marks)]
        passed = _passed(quiz, right, pass_share)
        if passed is not None:
            await record_quiz(
                store,
                user_id,
                quiz.topic,
                passed,
                at,
                settings,
                memory,
                quiz.run_id or str(quiz.id),
            )
    return QuizScore(right=sum(right), passed=passed)
