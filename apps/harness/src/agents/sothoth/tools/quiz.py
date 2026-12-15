import json
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial, update_wrapper
from uuid import UUID, uuid4

from langchain.tools import ToolRuntime
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.store.base import BaseStore
from pydantic import ConfigDict, Field, create_model
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.learner.errors import (
    QuizAlreadyMarked,
    QuizAnswersInvalid,
    QuizNotFound,
)
from src.agents.learner.quizzes import (
    Answer,
    ChoiceQuestion,
    Mark,
    Question,
    Quiz,
    answers_by_question,
    get_quiz,
    mark_choice,
    record_marks,
    save_quiz,
    sound_failures,
)
from src.agents.memory import MemoryStore
from src.agents.sothoth.completion_gate import code_failures
from src.agents.sothoth.mark_answer import mark_answer
from src.core.config import LearnerSettings, QuizSettings
from src.infrastructure.sources import SourceReader, claims

WRITE_QUIZ = "write_quiz"
"""The name of the tool whose arguments hold a quiz's answers"""


async def _write_quiz(
    store: Callable[[], BaseStore],
    user_id: UUID,
    reader: SourceReader,
    max_cited_lines: int,
    topic: str,
    questions: list[Question],
    check: bool,
    runtime: ToolRuntime,
) -> str:
    """Saves a quiz, or a check question, on topic once it is sound and answers with
    its id and questions for the user, without the answers"""
    snapshots = await reader.snapshots(runtime.state["scope_id"])
    failures = sound_failures(questions, check)
    for number, question in enumerate(questions, 1):
        cited = claims(question.citations)
        if not any(claim.citations for claim in cited):
            failures.append(f"Question {number} cites no source line.")
        failures += [
            f"Question {number}: {failure['reason']}"
            for claim in cited
            for failure in code_failures(claim, snapshots, max_cited_lines)
        ]
    if failures:
        raise ToolException(
            "The quiz isn't sound:\n"
            + "\n".join(f"- {failure}" for failure in failures)
        )
    quiz = Quiz(id=uuid4().hex, topic=topic, check=check, questions=tuple(questions))
    await save_quiz(store(), user_id, quiz)
    return json.dumps(
        {
            "quiz_id": quiz.id,
            "topic": topic,
            "check": check,
            "questions": [
                {"number": number, "question": question.question}
                | (
                    {"options": [option.text for option in question.options]}
                    if isinstance(question, ChoiceQuestion)
                    else {}
                )
                for number, question in enumerate(questions, 1)
            ],
        }
    )


def write_quiz_tool(
    store: Callable[[], BaseStore],
    user_id: UUID,
    reader: SourceReader,
    settings: QuizSettings,
    max_cited_lines: int,
) -> BaseTool:
    """write_quiz, which checks a quiz is sound against the snapshots reader holds for
    the research call and keeps it in store for user_id"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_write_quiz, store, user_id, reader, max_cited_lines), _write_quiz
        ),
        name=WRITE_QUIZ,
        args_schema=create_model(
            "WriteQuizArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
            topic=(str, Field(min_length=1, description="The topic the quiz tests")),
            questions=(
                list[Question],
                Field(
                    min_length=1,
                    max_length=settings.max_questions,
                    description="The questions, each citing the lines that answer it",
                ),
            ),
            check=(
                bool,
                Field(
                    default=False,
                    description="True for one check question ending an answer",
                ),
            ),
            runtime=(ToolRuntime, Field(description="The tool call's runtime")),
        ),
        handle_tool_error=True,
    )


async def _mark_quiz(
    engine: AsyncEngine,
    store: Callable[[], BaseStore],
    user_id: UUID,
    mark_model: Callable[[], BaseChatModel],
    pass_share: float,
    learner: LearnerSettings,
    memory: MemoryStore | None,
    quiz_id: str,
    answers: list[Answer],
) -> str:
    """Marks the user's answers to a quiz, records the result in what they know and
    says how each answer was marked"""
    try:
        quiz = await get_quiz(store(), user_id, quiz_id)
        marks: list[Mark] = []
        for number, (question, answer) in enumerate(
            zip(quiz.questions, answers_by_question(quiz, answers), strict=True), 1
        ):
            if isinstance(question, ChoiceQuestion):
                marks.append(mark_choice(number, question, answer))
                continue
            judged = await mark_answer(
                mark_model,
                question.question,
                question.reference_answer,
                answer.text or "",
            )
            marks.append(
                Mark(
                    question=number,
                    right=judged.right,
                    reason=judged.reason
                    if judged.right
                    else f"{judged.reason} Reference: {question.reference_answer}",
                )
            )
        passed = await record_marks(
            engine,
            store(),
            user_id,
            quiz,
            marks,
            datetime.now(UTC),
            pass_share,
            learner,
            memory,
        )
    except (QuizNotFound, QuizAlreadyMarked, QuizAnswersInvalid) as error:
        raise ToolException(str(error)) from error
    return "\n".join(
        [
            *(
                f"{mark.question}. {'right' if mark.right else 'wrong'}: {mark.reason}"
                for mark in marks
            ),
            f"Recorded: {'passed' if passed else 'not passed'}, on {quiz.topic}.",
        ]
    )


def mark_quiz_tool(
    engine: AsyncEngine,
    store: Callable[[], BaseStore],
    user_id: UUID,
    mark_model: Callable[[], BaseChatModel],
    settings: QuizSettings,
    learner: LearnerSettings,
    memory: MemoryStore | None,
) -> BaseTool:
    """mark_quiz, which marks user_id's answers to a quiz in store, choice answers by
    code and open ones with mark_model, and records the result, once per quiz, through
    engine"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(
                _mark_quiz,
                engine,
                store,
                user_id,
                mark_model,
                settings.pass_share,
                learner,
                memory,
            ),
            _mark_quiz,
        ),
        name="mark_quiz",
        args_schema=create_model(
            "MarkQuizArgs",
            __config__=ConfigDict(extra="forbid"),
            quiz_id=(str, Field(description="The id write_quiz gave the quiz")),
            answers=(
                list[Answer],
                Field(min_length=1, description="The user's answer to each question"),
            ),
        ),
        handle_tool_error=True,
    )
