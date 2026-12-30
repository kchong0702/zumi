from datetime import UTC, datetime
from functools import partial
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status

from src.agents.learner import TopicLevel, get_levels
from src.agents.learner.errors import (
    QuizAlreadyMarked,
    QuizAnswersInvalid,
    QuizNotFound,
)
from src.agents.learner.quizzes import (
    Answer,
    Mark,
    ShownQuiz,
    answers_by_question,
    find_quiz,
    list_shown_quizzes,
    record_marks,
)
from src.agents.sothoth.mark_answer import mark_answers
from src.agents.sothoth.spend_limit_middleware import daily_limit_answer
from src.app.agui.usage import RunUsage, save_usage
from src.app.preferences import get_preferences
from src.auth.dependencies import current_user
from src.auth.schemas import User
from src.features.quizzes.enums import QuestionFormat
from src.features.threads.enums import ThreadKind

router = APIRouter(prefix="/learner")


@router.get("/topics")
async def topic_levels(
    request: Request, user: Annotated[User, Depends(current_user)]
) -> list[TopicLevel]:
    """How well the caller knows each of their topics now"""
    return await get_levels(
        request.app.state.learner_store,
        user.id,
        None,
        datetime.now(UTC),
        request.app.state.learner,
        thread_id=None,
    )


@router.get("/quizzes")
async def thread_quizzes(
    request: Request,
    thread_id: UUID,
    user: Annotated[User, Depends(current_user)],
) -> list[ShownQuiz]:
    """The quizzes and check questions the thread's runs wrote for the caller, oldest
    first, with their marked answers and without the right ones"""
    return await list_shown_quizzes(
        request.app.state.sessions,
        user.id,
        thread_id,
        request.app.state.quiz.pass_share,
    )


@router.post("/quizzes/{quiz_id}/answers")
async def answer_quiz(
    request: Request,
    quiz_id: str,
    answers: list[Answer],
    user: Annotated[User, Depends(current_user)],
) -> list[Mark]:
    """Marks the caller's answers to questions of their quiz, and records its result
    once every question has an answer; 402 for an open answer at their daily limit"""
    try:
        quiz = await find_quiz(request.app.state.sessions, user.id, quiz_id)
        ordered = answers_by_question(quiz, answers)
        if any(
            quiz.questions[answer.question - 1].format == QuestionFormat.free_text
            for answer in ordered
        ):
            preferences = await get_preferences(
                request.app.state.learner_store, user.id
            )
            refusal = await daily_limit_answer(
                request.app.state.sessions,
                user.id,
                preferences.limited(request.app.state.spend),
            )
            if refusal is not None:
                raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, refusal)
        served = request.app.state.agents[ThreadKind.research]
        usage = RunUsage(
            served.name,
            served.model_provider,
            request.app.state.spend,
            partial(
                save_usage,
                request.app.state.sessions,
                user.id,
                quiz.run_id or str(quiz.id),
            ),
        )
        try:
            marks = await mark_answers(
                request.app.state.mark_model, quiz, ordered, usage
            )
        finally:
            await usage.saved()
        await record_marks(
            request.app.state.sessions,
            request.app.state.learner_store,
            user.id,
            quiz,
            ordered,
            marks,
            datetime.now(UTC),
            request.app.state.quiz.pass_share,
            request.app.state.learner,
            request.app.state.memory,
        )
    except QuizNotFound as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
    except QuizAlreadyMarked as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except QuizAnswersInvalid as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)
        ) from error
    return marks
