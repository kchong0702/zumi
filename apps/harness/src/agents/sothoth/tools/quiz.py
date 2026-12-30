import json
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial, update_wrapper
from uuid import UUID, uuid4

from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.store.base import BaseStore
from pydantic import ConfigDict, Field, create_model
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.learner.errors import (
    QuizAlreadyMarked,
    QuizAnswersInvalid,
    QuizNotFound,
)
from src.agents.learner.quizzes import (
    WRITE_QUIZ,
    Answer,
    ChoiceQuestion,
    Mark,
    Question,
    answers_by_question,
    find_quiz,
    mark_choice,
    record_marks,
    sound_failures,
)
from src.agents.memory import MemoryStore
from src.agents.sothoth.completion_gate import code_failures
from src.agents.sothoth.mark_answer import mark_answer
from src.core.config import LearnerSettings, QuizSettings
from src.features.quizzes.enums import QuestionFormat, QuizType
from src.features.quizzes.repository import create_quiz
from src.features.quizzes.schemas import (
    QuizCitationWrite,
    QuizOptionWrite,
    QuizQuestionWrite,
    QuizWrite,
)
from src.infrastructure.sources import SourceReader, claims


async def _write_quiz(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    run_id: UUID,
    reader: SourceReader,
    max_cited_lines: int,
    topic: str,
    questions: list[Question],
    check: bool,
) -> str:
    """Saves a quiz, or a check question, on topic once it is sound and answers with
    its id and questions for the user, without the answers"""
    reads = {read.snapshot_id: read for read in await reader.reads()}
    snapshots = {
        snapshot_id: read.text.split("\n") for snapshot_id, read in reads.items()
    }
    failures = sound_failures(questions, check)
    cited = [claims(question.citations) for question in questions]
    for number, question_claims in enumerate(cited, 1):
        if not any(claim.citations for claim in question_claims):
            failures.append(f"Question {number} cites no source line.")
        failures += [
            f"Question {number}: {failure['reason']}"
            for claim in question_claims
            for failure in code_failures(claim, snapshots, {}, {}, max_cited_lines, {})
        ]
    if failures:
        raise ToolException(
            "The quiz isn't sound:\n"
            + "\n".join(f"- {failure}" for failure in failures)
        )
    quiz = QuizWrite(
        id=uuid4(),
        user_id=user_id,
        run_id=run_id,
        topic=topic,
        type=QuizType.quick if check else QuizType.full,
        questions=tuple(
            QuizQuestionWrite(
                format=QuestionFormat.multiple_choice
                if isinstance(question, ChoiceQuestion)
                else QuestionFormat.free_text,
                question=question.question,
                reference_answer=None
                if isinstance(question, ChoiceQuestion)
                else question.reference_answer,
                options=tuple(
                    QuizOptionWrite(text=option.text, correct=option.correct)
                    for option in question.options
                )
                if isinstance(question, ChoiceQuestion)
                else (),
                citations=tuple(
                    QuizCitationWrite(
                        source_id=reads[citation.source_id].source_id,
                        version=reads[citation.source_id].version,
                        line_start=citation.first,
                        line_end=citation.last,
                    )
                    for claim in question_claims
                    for citation in claim.citations
                ),
            )
            for question, question_claims in zip(questions, cited, strict=True)
        ),
    )
    await create_quiz(sessions, quiz)
    return json.dumps(
        {
            "quiz_id": quiz.id.hex,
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
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    run_id: UUID,
    reader: SourceReader,
    settings: QuizSettings,
    max_cited_lines: int,
) -> BaseTool:
    """write_quiz, which checks a quiz is sound against the snapshots reader holds for
    run_id and records it for user_id through sessions"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_write_quiz, sessions, user_id, run_id, reader, max_cited_lines),
            _write_quiz,
        ),
        name=WRITE_QUIZ,
        args_schema=create_model(
            "WriteQuizArgs",
            __config__=ConfigDict(extra="forbid"),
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
        ),
        handle_tool_error=True,
    )


async def _mark_quiz(
    sessions: async_sessionmaker[AsyncSession],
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
        quiz = await find_quiz(sessions, user_id, quiz_id)
        ordered = answers_by_question(quiz, answers)
        marks: list[Mark] = []
        for answer in ordered:
            number = answer.question
            question = quiz.questions[number - 1]
            if question.format == QuestionFormat.multiple_choice:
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
                    else f"{judged.reason} The right answer is “{question.reference_answer}”",
                )
            )
        passed = await record_marks(
            sessions,
            store(),
            user_id,
            quiz,
            ordered,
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
            f"Recorded on {quiz.topic}: the quiz still has unanswered questions."
            if passed is None
            else f"Recorded: {'passed' if passed else 'not passed'}, on {quiz.topic}.",
        ]
    )


def mark_quiz_tool(
    sessions: async_sessionmaker[AsyncSession],
    store: Callable[[], BaseStore],
    user_id: UUID,
    mark_model: Callable[[], BaseChatModel],
    settings: QuizSettings,
    learner: LearnerSettings,
    memory: MemoryStore | None,
) -> BaseTool:
    """mark_quiz, which marks user_id's answers to a stored quiz, choice answers
    by code and open ones with mark_model, keeps them once per quiz and records the
    result in the learner model in store"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(
                _mark_quiz,
                sessions,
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
                Field(
                    min_length=1,
                    description="The user's answer to each question they answered",
                ),
            ),
        ),
        handle_tool_error=True,
    )
