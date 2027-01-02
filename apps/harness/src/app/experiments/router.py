from collections.abc import AsyncIterator
from contextlib import ExitStack, aclosing
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr

from src.auth.dependencies import bearer, current_user
from src.auth.schemas import User
from src.features.experiments.domain import is_note
from src.features.experiments.schemas import ExperimentRead, ExperimentView
from src.features.experiments.service import ExperimentService
from src.infrastructure.experiments import NAME_PATTERN, ExperimentUnrunnable

router = APIRouter(prefix="/experiments")


def _note_path(path: str) -> str:
    """path when an experiment can be added to a note there"""
    if not is_note(PurePosixPath(path)):
        raise ValueError(f"{path} isn't a note an experiment can be added to")
    return path


Name = Annotated[str, Path(pattern=NAME_PATTERN)]
"""An experiment's name in a path"""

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

    run: str = Field(pattern=r"^run_[0-9]+$")
    """The run whose card was added, such as run_12"""


def experiments(request: Request) -> ExperimentService:
    """How the harness runs and files experiments"""
    return request.app.state.experiments


@router.get("/{name}")
async def experiment(
    name: Name,
    user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    service: Annotated[ExperimentService, Depends(experiments)],
) -> ExperimentView:
    """The caller's experiment: its runs and whether they edited its code since the
    last one; 503 when their wiki can't be reached"""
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
    _: Annotated[None, Depends(experiment_slot)],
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
    result there; 404 when either is missing, 422 for a path that holds no notes, 503
    when their wiki can't be reached"""
    return await service.add_to_note(
        user.id, credentials.credentials, name, added.note, added.run
    )
