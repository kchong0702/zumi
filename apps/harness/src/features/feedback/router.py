from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from src.auth.dependencies import current_user
from src.auth.schemas import User
from src.features.feedback.schemas import AnswerRating
from src.features.feedback.service import FeedbackService
from src.features.runs.router import callers_run
from src.features.runs.schemas import RunRead

router = APIRouter()


def get_feedback_service(request: Request) -> FeedbackService:
    """The feedback service on the app's evals settings"""
    return FeedbackService(request.app.state.evals)


@router.post(
    "/runs/{run_id}/feedback",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def rate_answer(
    rating: AnswerRating,
    run: Annotated[RunRead, Depends(callers_run)],
    user: Annotated[User, Depends(current_user)],
    service: Annotated[FeedbackService, Depends(get_feedback_service)],
) -> None:
    """Records the caller's thumbs up or down, and comment, on one of their ended runs'
    answer in MLflow, replacing their earlier one; 409 while it runs, 404 without its
    trace, 503 untraced or when MLflow doesn't answer in [evals] mlflow_timeout_s"""
    await service.rate(user.id, run, rating)
