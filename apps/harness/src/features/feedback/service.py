from uuid import UUID

from src.core.config import EvalsSettings
from src.core.exceptions import Conflict, InvalidInput, NotFound, ServiceUnavailable
from src.features.feedback.schemas import AnswerRating
from src.features.runs.enums import RunStatus
from src.features.runs.schemas import RunRead
from src.infrastructure import MlflowUnreachable, RunsNotTraced, TraceNotFound, rate_run


class FeedbackService:
    def __init__(self, evals: EvalsSettings) -> None:
        """Holds the evals settings, with the longest comment and MLflow's timeout"""
        self._evals = evals

    async def rate(self, user_id: UUID, run: RunRead, rating: AnswerRating) -> None:
        """Records the user's rating of the ended run's answer in MLflow, replacing their
        earlier one; 409 while it runs, 404 without its trace, 503 untraced or slow"""
        if (
            rating.comment is not None
            and len(rating.comment) > self._evals.max_comment_chars
        ):
            raise InvalidInput(
                f"A comment holds at most {self._evals.max_comment_chars} characters"
            )
        if run.status == RunStatus.running:
            raise Conflict(f"Run {run.id} has no answer to rate yet")
        try:
            await rate_run(
                run.id,
                str(user_id),
                rating.rating == "up",
                rating.comment,
                self._evals.mlflow_timeout_s,
            )
        except (RunsNotTraced, MlflowUnreachable) as error:
            raise ServiceUnavailable(str(error)) from error
        except TraceNotFound as error:
            raise NotFound(str(error)) from error
