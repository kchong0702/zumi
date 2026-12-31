import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial, update_wrapper
from uuid import UUID, uuid4

import structlog
from fastmcp.client.client import CallToolResult
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, JsonValue, create_model
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.checks.citation_checker import code_failures
from src.agents.sothoth.tools.mark_answer import mark_answers
from src.core.config import LearnerSettings, QuizSettings
from src.features.quizzes.enums import QuestionFormat, QuizType
from src.features.quizzes.errors import (
    QuizAlreadyMarked,
    QuizAnswersInvalid,
    QuizNotFound,
)
from src.features.quizzes.learner_model import get_levels, topic_key
from src.features.quizzes.quizzes import (
    WRITE_QUIZ,
    Answer,
    ChoiceQuestion,
    Question,
    answers_by_question,
    find_quiz,
    record_marks,
    sound_failures,
)
from src.features.quizzes.repository import create_quiz, list_topic_cards
from src.features.quizzes.schemas import (
    QuizCitationWrite,
    QuizOptionWrite,
    QuizQuestionWrite,
    QuizRead,
    QuizWrite,
)
from src.features.quizzes.tag_topics import tag_topics
from src.infrastructure.sources import SourceReader, claims

type Retain = Callable[[dict[str, JsonValue]], Awaitable[CallToolResult]]


async def _known_topics(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    learner: LearnerSettings,
) -> list[str]:
    """The labels of the user's topics, up to max_listed_topics"""
    return [
        card.topic
        for card in await list_topic_cards(
            sessions, user_id, None, learner.max_listed_topics
        )
    ]


async def _write_quiz(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    run_id: UUID,
    reader: SourceReader,
    max_cited_lines: int,
    label_model: Callable[[], BaseChatModel],
    learner: LearnerSettings,
    topic: str,
    questions: list[Question],
    check: bool,
) -> str:
    """Saves a quiz, or a check question, once it is sound, on topic as the labels
    model names it from the user's topics, and answers with its id and questions for
    the user, without the answers"""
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
            for failure in code_failures(claim, snapshots, {}, max_cited_lines)
        ]
    if failures:
        raise ToolException(
            "The quiz isn't sound:\n"
            + "\n".join(f"- {failure}" for failure in failures)
        )
    labels = await tag_topics(
        label_model, topic, await _known_topics(sessions, user_id, learner), 1
    )
    quiz = QuizWrite(
        id=uuid4(),
        user_id=user_id,
        run_id=run_id,
        topic=topic_key(labels[0] if labels else topic),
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
            "topic": quiz.topic,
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
    label_model: Callable[[], BaseChatModel],
    learner: LearnerSettings,
) -> BaseTool:
    """write_quiz, which checks a quiz is sound against the snapshots reader holds for
    run_id and records it for user_id through sessions, on its topic's label"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(
                _write_quiz,
                sessions,
                user_id,
                run_id,
                reader,
                max_cited_lines,
                label_model,
                learner,
            ),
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


async def _retain_result(retain: Retain, quiz: QuizRead, right: int) -> None:
    """Keeps a one-line fact of a marked quiz's result in Hindsight through retain"""
    log = structlog.stdlib.get_logger().bind(quiz_id=quiz.id.hex)
    try:
        kept = await retain(
            {
                "content": f"The user got {right} of {len(quiz.questions)} right in a"
                f" quiz on {quiz.topic}.",
                "document_id": f"quiz-{quiz.id.hex}",
            }
        )
    except Exception:
        log.warning("retaining the quiz's result failed", exc_info=True)
    else:
        if kept.is_error:
            log.warning("Hindsight refused the quiz's result")


async def _mark_quiz(
    sessions: async_sessionmaker[AsyncSession],
    retain: Retain | None,
    user_id: UUID,
    mark_model: Callable[[], BaseChatModel],
    pass_share: float,
    learner: LearnerSettings,
    quiz_id: str,
    answers: list[Answer],
) -> str:
    """Marks the user's answers to a quiz and says how each was marked; once every
    question is marked, reviews the user's card on its topic and retains the result"""
    try:
        quiz = await find_quiz(sessions, user_id, quiz_id)
        ordered = answers_by_question(quiz, answers)
        marks = await mark_answers(mark_model, quiz, ordered)
        score = await record_marks(
            sessions,
            user_id,
            quiz,
            ordered,
            marks,
            datetime.now(UTC),
            pass_share,
            learner,
        )
    except (QuizNotFound, QuizAlreadyMarked, QuizAnswersInvalid) as error:
        raise ToolException(str(error)) from error
    if score.passed is not None and retain is not None:
        await _retain_result(retain, quiz, score.right)
    return "\n".join(
        [
            *(
                f"{mark.question}. {'right' if mark.right else 'wrong'}: {mark.reason}"
                for mark in marks
            ),
            f"Recorded on {quiz.topic}: the quiz still has unanswered questions."
            if score.passed is None
            else f"Recorded: {'passed' if score.passed else 'not passed'}, on "
            f"{quiz.topic}, with {score.right} of {len(quiz.questions)} right.",
        ]
    )


def mark_quiz_tool(
    sessions: async_sessionmaker[AsyncSession],
    retain: Retain | None,
    user_id: UUID,
    mark_model: Callable[[], BaseChatModel],
    settings: QuizSettings,
    learner: LearnerSettings,
) -> BaseTool:
    """mark_quiz, which marks user_id's answers to a stored quiz, choice answers
    by code and open ones with mark_model, keeps each once, reviews the user's card
    on its topic and keeps the result in Hindsight through retain, when given"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(
                _mark_quiz,
                sessions,
                retain,
                user_id,
                mark_model,
                settings.pass_share,
                learner,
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


async def _get_topic_levels(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    label_model: Callable[[], BaseChatModel],
    learner: LearnerSettings,
    question: str,
) -> str:
    """How well the user knows each topic of question, one `- topic: level` a line"""
    topics = await tag_topics(
        label_model,
        question,
        await _known_topics(sessions, user_id, learner),
        learner.max_topics,
    )
    levels = await get_levels(sessions, user_id, topics, datetime.now(UTC), learner)
    return (
        "\n".join(f"- {level.topic}: {level.level}" for level in levels)
        or "The question names no topic to learn."
    )


def get_topic_levels_tool(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    label_model: Callable[[], BaseChatModel],
    learner: LearnerSettings,
) -> BaseTool:
    """get_topic_levels, which names a question's topics with label_model and says
    how well user_id knows each from their marked quizzes"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_get_topic_levels, sessions, user_id, label_model, learner),
            _get_topic_levels,
        ),
        name="get_topic_levels",
        args_schema=create_model(
            "GetTopicLevelsArgs",
            __config__=ConfigDict(extra="forbid"),
            question=(
                str,
                Field(min_length=1, description="The user's question or topic"),
            ),
        ),
    )
