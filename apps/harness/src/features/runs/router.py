import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Annotated
from uuid import UUID

from ag_ui.core import (
    AudioPart,
    DocumentPart,
    FileSource,
    ImagePart,
    RunAgentInput,
    UserMessage,
    VideoPart,
)
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.approvals.router import get_approval_service
from src.auth.dependencies import bearer, current_user
from src.auth.schemas import User
from src.core.runners.runner import Runner
from src.db.session import database
from src.features.approvals.service import ApprovalService
from src.features.runs.schemas import ForwardedProps, RunRead
from src.features.runs.service import RunService
from src.features.threads.router import get_thread_service
from src.features.threads.service import ThreadService

router = APIRouter()


def runner(request: Request) -> Runner:
    """What keeps the agents' runs"""
    return request.app.state.runner


def get_run_service(
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    runs: Annotated[Runner, Depends(runner)],
    threads: Annotated[ThreadService, Depends(get_thread_service)],
    approvals: Annotated[ApprovalService, Depends(get_approval_service)],
    request: Request,
) -> RunService:
    """The run service on the harness's tables, the runner and the agents"""
    return RunService(
        sessions,
        runs,
        request.app.state.registry,
        request.app.state.agents,
        threads,
        approvals,
        request.app.state.spend,
    )


def _checked(message: UserMessage) -> UserMessage:
    """message when each picture and file in it is an upload with its type and name;
    415 for audio or video, 422 for another picture or file"""
    if isinstance(message.content, str):
        return message
    for part in message.content:
        if isinstance(part, AudioPart | VideoPart):
            raise HTTPException(
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                "Audio and video can't be sent yet",
            )
        if isinstance(part, ImagePart | DocumentPart) and not (
            isinstance(part.source, FileSource)
            and part.source.provider == "zumi"
            and re.fullmatch("[0-9a-f]{64}", part.source.value)
            and part.source.mime_type
            and isinstance(part.metadata, dict)
            and isinstance(part.metadata.get("filename"), str)
        ):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "A picture or file must be an upload: a zumi file source with its "
                "SHA-256 and mimeType, and metadata with its filename",
            )
    return message


def user_message(run: RunAgentInput) -> UserMessage | None:
    """The client's last user message, checked, the only one a run takes, none for a
    run that resumes the thread with the user's decision; 422 when it sent neither"""
    if run.resume:
        return None
    message = next(
        (
            message
            for message in reversed(run.messages)
            if isinstance(message, UserMessage)
        ),
        None,
    )
    if message is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "A run needs a user message"
        )
    return _checked(message)


def forwarded_props(
    run: RunAgentInput,
    user: Annotated[User, Depends(current_user)],
    request: Request,
) -> ForwardedProps:
    """The run's forwardedProps; 422 for anything but a known mode and source, 403
    for an eval source from any client but EVALS_KEYCLOAK_CLIENT_ID"""
    try:
        props = ForwardedProps.model_validate(run.forwarded_props or {})
    except ValidationError as error:
        raise RequestValidationError(
            [
                {**detail, "loc": ("body", "forwardedProps", *detail["loc"])}
                for detail in error.errors()
            ]
        ) from error
    if props.source == "eval" and user.client_id != request.app.state.evals_client_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the eval commands may run an eval"
        )
    return props


async def callers_run(
    run_id: UUID,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[RunService, Depends(get_run_service)],
) -> RunRead:
    """One of the caller's runs; 404 when they have none by that id"""
    return await service.get(user.id, run_id)


async def started_run(
    run: RunAgentInput,
    user: Annotated[User, Depends(current_user)],
    message: Annotated[UserMessage | None, Depends(user_message)],
    props: Annotated[ForwardedProps, Depends(forwarded_props)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    service: Annotated[RunService, Depends(get_run_service)],
) -> UUID:
    """Starts the run through the run service, or finds it, before its events stream"""
    return await service.start(user, run, message, props, credentials.credentials)


@router.post("/runs", response_class=EventSourceResponse)
async def run_agent(
    run_id: Annotated[UUID, Depends(started_run)],
    runs: Annotated[Runner, Depends(runner)],
    last_event_id: Annotated[int, Header()] = 0,
) -> AsyncIterator[ServerSentEvent]:
    """Streams the run's AG-UI events, after Last-Event-ID when sent, until it ends"""
    async with aclosing(runs.run_events(run_id, last_event_id)) as events:
        async for event in events:
            yield ServerSentEvent(
                raw_data=event.data, id=None if event.id is None else str(event.id)
            )


@router.get("/runs/{run_id}")
async def run_status(run: Annotated[RunRead, Depends(callers_run)]) -> RunRead:
    """Where one of the caller's runs is"""
    return run


@router.get("/runs/{run_id}/events", response_class=EventSourceResponse)
async def run_events(
    run: Annotated[RunRead, Depends(callers_run)],
    runs: Annotated[Runner, Depends(runner)],
    last_event_id: Annotated[int, Header()] = 0,
) -> AsyncIterator[ServerSentEvent]:
    """Streams one of the caller's runs' AG-UI events, after Last-Event-ID when sent,
    until it ends"""
    async with aclosing(runs.run_events(run.id, last_event_id)) as events:
        async for event in events:
            yield ServerSentEvent(
                raw_data=event.data, id=None if event.id is None else str(event.id)
            )


@router.post(
    "/runs/{run_id}/cancel",
    status_code=status.HTTP_202_ACCEPTED,
    response_class=Response,
)
async def cancel_run(
    run: Annotated[RunRead, Depends(callers_run)],
    service: Annotated[RunService, Depends(get_run_service)],
) -> None:
    """Cancels one of the caller's runs; 409 when it already ended"""
    await service.cancel(run)


@router.put(
    "/runs/{run_id}/message",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def edit_queued_message(
    message: UserMessage,
    run: Annotated[RunRead, Depends(callers_run)],
    service: Annotated[RunService, Depends(get_run_service)],
) -> None:
    """Replaces the message of one of the caller's queued runs with message, checked;
    409 once it left the queue"""
    await service.edit_queued(run, _checked(message))


@router.delete(
    "/runs/{run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def delete_queued_message(
    run: Annotated[RunRead, Depends(callers_run)],
    service: Annotated[RunService, Depends(get_run_service)],
) -> None:
    """Deletes the message of one of the caller's queued runs, which ends as
    cancelled; 409 once it left the queue"""
    await service.delete_queued(run)


@router.post(
    "/runs/{run_id}/send-now",
    status_code=status.HTTP_202_ACCEPTED,
    response_class=Response,
)
async def send_queued_message_now(
    run: Annotated[RunRead, Depends(callers_run)],
    service: Annotated[RunService, Depends(get_run_service)],
) -> None:
    """Cancels the run holding the thread of one of the caller's queued runs, which
    then runs before the thread's other queued runs; 409 for a run that yields or
    left the queue"""
    await service.send_now(run)
