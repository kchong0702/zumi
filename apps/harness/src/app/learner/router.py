from datetime import UTC, datetime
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
from src.app.auth import verified_claims
from src.app.schemas import Claims

router = APIRouter(prefix="/learner")


@router.get("/topics")
async def topic_levels(
    request: Request, claims: Annotated[Claims, Depends(verified_claims)]
) -> list[TopicLevel]:
    """How well the caller knows each of their topics now"""
    return await get_levels(
        request.app.state.learner_store,
        claims.user_id,
        None,
        datetime.now(UTC),
        request.app.state.learner,
        thread_id=None,
    )


@router.get("/quizzes")
async def thread_quizzes(
    request: Request,
    thread_id: UUID,
    claims: Annotated[Claims, Depends(verified_claims)],
) -> list[ShownQuiz]:
    """The quizzes and check questions the thread's runs wrote for the caller, oldest
    first, with their marked answers and without the right ones"""
    return await list_shown_quizzes(
        request.app.state.sessions,
        claims.user_id,
        thread_id,
        request.app.state.quiz.pass_share,
    )


@router.post("/quizzes/{quiz_id}/answers")
async def answer_quiz(
    request: Request,
    quiz_id: str,
    answers: list[Answer],
    claims: Annotated[Claims, Depends(verified_claims)],
) -> list[Mark]:
    """Marks the caller's answers to questions of their quiz, and records its result
    once every question has an answer"""
    try:
        quiz = await find_quiz(request.app.state.sessions, claims.user_id, quiz_id)
        ordered = answers_by_question(quiz, answers)
        marks = await mark_answers(request.app.state.mark_model, quiz, ordered)
        await record_marks(
            request.app.state.sessions,
            request.app.state.learner_store,
            claims.user_id,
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
