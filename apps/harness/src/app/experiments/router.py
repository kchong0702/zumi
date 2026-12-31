from collections.abc import AsyncIterator
from contextlib import ExitStack, aclosing
from datetime import datetime
from pathlib import PurePosixPath
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr

from src.auth.dependencies import bearer, current_user
from src.auth.schemas import User
from src.core.runners.runner import Runner
from src.features.experiments.domain import is_note
from src.features.experiments.schemas import (
    ExperimentRead,
    ExperimentView,
    ShownExperiment,
)
from src.features.experiments.service import ExperimentService
from src.features.runs.router import runner
from src.infrastructure.experiments import NAME_PATTERN, ExperimentUnrunnable

router = APIRouter(prefix="/experiments")


def _note_path(path: str) -> str:
    """path when an experiment can be added to a note there"""
    if not is_note(PurePosixPath(path)):
        raise ValueError(f"{path} isn't a note an experiment can be added to")
    return path


Name = Annotated[str, Path(pattern=NAME_PATTERN)]
"""An experiment's name in a path"""

RUN_PATTERN = r"^run_[0-9]+$"
"""An experiment run's id, such as run_12"""

NotePath = Annotated[
    str, Field(pattern=r"^[^/.][^\\]*\.md$"), AfterValidator(_note_path)
]
"""A note's path in the wiki, such as kubernetes/pods.md"""


class AddToNote(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    note: NotePath
    """The note to add it to"""

    run: str = Field(pattern=RUN_PATTERN)
    """The run whose card was added, such as run_12"""


def experiments(request: Request) -> ExperimentService:
    """How the harness runs and files experiments"""
    return request.app.state.experiments


@router.get("")
async def thread_experiments(
    thread_id: UUID,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[ExperimentService, Depends(experiments)],
    runs: Annotated[Runner, Depends(runner)],
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ShownExperiment]:
    """The experiments the caller's runs did, oldest first, of the page of the thread's
    messages before and limit name, with those of a run that is still going"""
    return await service.thread_experiments(user.id, thread_id, before, limit, runs)


@router.get("/{name}")
async def experiment(
    name: Name,
    user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    service: Annotated[ExperimentService, Depends(experiments)],
) -> ExperimentView:
    """The caller's experiment: its runs and which of its code they edited; 503 when
    their wiki can't be reached"""
    return await service.view(user.id, credentials.credentials, name)


async def latest_experiment(
    name: Name,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[ExperimentService, Depends(experiments)],
) -> ExperimentRead:
    """The newest row of the caller's experiment called name; 404 when they have
    none"""
    return await service.latest(user.id, name)


def e2b_api_key(
    service: Annotated[ExperimentService, Depends(experiments)],
) -> SecretStr:
    """E2B's API key; 503 when the harness has none"""
    return service.e2b_api_key()


async def under_daily_limit(
    user: Annotated[User, Depends(current_user)],
    service: Annotated[ExperimentService, Depends(experiments)],
    daily_limit: Annotated[float, Query(alias="dailyLimit", gt=0, allow_inf_nan=False)],
) -> None:
    """Refuses the caller's run with 402 once they reached their daily limit, which the
    Zumi API sends"""
    refusal = await service.daily_limit_refusal(user.id, daily_limit)
    if refusal is not None:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, refusal)


async def experiment_slot(
    user: Annotated[User, Depends(current_user)],
    service: Annotated[ExperimentService, Depends(experiments)],
) -> AsyncIterator[None]:
    """Holds a slot for the caller's run while its response streams; 429 with
    Retry-After when the process or the caller runs as many experiments as they
    may"""
    with ExitStack() as stack:
        try:
            stack.enter_context(service.slot(user.id))
        except ExperimentUnrunnable as error:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                str(error),
                headers={"Retry-After": str(service.retry_after_s)},
            ) from error
        yield


@router.post("/{name}/runs", response_class=EventSourceResponse)
async def run_experiment(
    name: Name,
    latest: Annotated[ExperimentRead, Depends(latest_experiment)],
    key: Annotated[SecretStr, Depends(e2b_api_key)],
    _limit: Annotated[None, Depends(under_daily_limit)],
    _slot: Annotated[None, Depends(experiment_slot)],
    user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    service: Annotated[ExperimentService, Depends(experiments)],
) -> AsyncIterator[ServerSentEvent]:
    """Runs the code of the caller's experiment in their wiki in the sandbox, declared
    again as theirs when they changed it, and updates each note it is in, streaming
    started, output as the code prints it, then finished with its card or failed with
    why"""
    async with aclosing(
        service.run(user.id, credentials.credentials, name, latest, key)
    ) as events:
        async for event, data in events:
            yield ServerSentEvent(event=event, data=data)


@router.post("/{name}/note")
async def add_to_note(
    name: Name,
    added: AddToNote,
    user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    service: Annotated[ExperimentService, Depends(experiments)],
) -> ExperimentView:
    """Files the run of the caller's experiment into the note, in place of its earlier
    result there; 404 when either is missing, 409 when they changed the result there,
    422 for a path that holds no notes, 503 when their wiki can't be reached"""
    return await service.add_to_note(
        user.id, credentials.credentials, name, added.note, added.run
    )


@router.delete("/{name}/note")
async def undo_add_to_note(
    name: Name,
    run: Annotated[str, Query(pattern=RUN_PATTERN)],
    note: Annotated[NotePath, Query()],
    user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    service: Annotated[ExperimentService, Depends(experiments)],
) -> ExperimentView:
    """Puts back the result the note showed before run was first added, or takes run's
    out, and does nothing when the note doesn't show run; the errors are add_to_note's"""
    return await service.undo_add_to_note(
        user.id, credentials.credentials, name, run, note
    )
