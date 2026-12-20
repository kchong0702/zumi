from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from src.auth.dependencies import current_user
from src.auth.schemas import User
from src.features.quizzes.enums import QuestionFormat
from src.features.quizzes.errors import (
    QuizAlreadyMarked,
    QuizAnswersInvalid,
    QuizNotFound,
)
from src.features.quizzes.learner_model import TopicLevel, get_levels
from src.features.quizzes.quizzes import (
    Answer,
    Mark,
    answers_by_question,
    find_quiz,
    mark_choice,
    record_marks,
)

router = APIRouter(prefix="/learner")


@router.get("/topics")
async def topic_levels(
    request: Request, user: Annotated[User, Depends(current_user)]
) -> list[TopicLevel]:
    """How well the caller knows each of their topics now"""
    return await get_levels(
        request.app.state.store,
        user.id,
        None,
        datetime.now(UTC),
        request.app.state.learner,
        thread_id=None,
    )


@router.post("/quizzes/{quiz_id}/answers")
async def answer_quiz(
    request: Request,
    quiz_id: str,
    answers: list[Answer],
    user: Annotated[User, Depends(current_user)],
) -> list[Mark]:
    """Marks the caller's answers to their quiz of choice questions, such as a check
    question, and records the result"""
    try:
        quiz = await find_quiz(request.app.state.sessions, user.id, quiz_id)
        if any(
            question.format != QuestionFormat.multiple_choice
            for question in quiz.questions
        ):
            raise QuizAnswersInvalid(
                "This quiz has open questions, which only a run can mark: answer it "
                "in the chat."
            )
        ordered = answers_by_question(quiz, answers)
        marks = [
            mark_choice(number, question, answer)
            for number, (question, answer) in enumerate(
                zip(quiz.questions, ordered, strict=True), 1
            )
        ]
        await record_marks(
            request.app.state.sessions,
            request.app.state.store,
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
