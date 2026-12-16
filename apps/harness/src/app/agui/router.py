from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import datetime
from functools import cache
from pathlib import Path
from string import Template
from typing import Annotated, Literal, Self
from uuid import UUID

from ag_ui.core import RunAgentInput, UserMessage
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic.alias_generators import to_camel
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.enums import Mode
from src.agents.prompt import read_prompt
from src.agents.untrusted import untrusted
from src.app.agui.events import user_text
from src.app.agui.runner import Runner
from src.app.agui.served_agent import ServedAgent
from src.app.auth import bearer, verified_claims
from src.app.types import Claims
from src.core.config import EvalsSettings
from src.infrastructure import MlflowUnreachable, RunsNotTraced, TraceNotFound, rate_run
from src.infrastructure.persistence import (
    DeepResearchRun,
    RunExists,
    RunStatus,
    RunView,
    ThreadBusy,
    ThreadKind,
    ThreadMessage,
    ThreadView,
    get_answer_text,
    get_or_create_thread,
    get_run,
    get_thread,
    list_deep_research_runs,
    list_thread_messages,
    list_threads,
)

router = APIRouter()


class RunConflict(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    message: str
    """Why the run was refused"""

    run_id: str | None
    """The run already running on the thread, or none when the run id is taken on
    another thread"""


class NewThread(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: ThreadKind
    """What the conversation is for"""

    subject: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        pattern=r"^[^/\\\p{Cc}\p{Zl}\p{Zp}.][^/\\\p{Cc}\p{Zl}\p{Zp}]*$",
    )
    """The wiki subject folder the conversation is about, given only for a subject
    thread: one folder name, with no slash or backslash, no control character or
    line break, and no leading dot"""

    @model_validator(mode="after")
    def subject_only_on_subject_threads(self) -> Self:
        """Refuses a subject thread without a subject, and a subject on another kind"""
        if (self.kind == ThreadKind.subject) != (self.subject is not None):
            raise ValueError(
                "A subject thread needs a subject, and no other kind has one"
            )
        return self


class AnswerRating(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    rating: Literal["up", "down"]
    """Whether the user found the run's answer helpful"""

    comment: str | None = Field(default=None, min_length=1)
    """What the user says about the answer, at most [evals] max_comment_chars
    characters"""


class ForwardedProps(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    mode: Mode = Mode.normal
    """How the user asked for the message to be answered"""

    refresh: str | None = Field(default=None, pattern=r"^src_[0-9a-f]{12}$")
    """The cited snapshot a run on a source refresh thread refreshes, given on those
    threads only"""

    source: Literal["real", "eval"] = "real"
    """Whether a user asked, or an eval command, whose run's trace stays out of the
    online judges and the review queue; eval only from the eval commands' client"""

    save: str | None = Field(default=None, min_length=1)
    """The id of an earlier answer of the research agent's in the thread to save as a
    note in the user's wiki"""


@cache
def _save_answer() -> str:
    """The message of a research call that saves an earlier answer as a note"""
    return read_prompt(Path(__file__).with_name("save_answer.md"))


def served_agent(agent: str, request: Request) -> ServedAgent:
    """The agent the path names; 404 when the harness serves none by that name"""
    served = request.app.state.agents.get(agent)
    if served is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No agent called {agent}")
    return served


def database(request: Request) -> AsyncEngine:
    """The engine on the harness's tables"""
    return request.app.state.engine


def runner(request: Request) -> Runner:
    """What works on agents' runs in this process"""
    return request.app.state.runner


def user_message(run: RunAgentInput) -> UserMessage | None:
    """The client's last user message, the only one a run takes, none for a run that
    resumes the thread with the user's decision; 422 when it sent neither"""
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
    return message


def forwarded_props(
    run: RunAgentInput,
    claims: Annotated[Claims, Depends(verified_claims)],
    request: Request,
) -> ForwardedProps:
    """The run's forwardedProps; 422 for anything but a known mode and source, 403
    for an eval source from any client but EVALS_CLIENT_ID"""
    try:
        props = ForwardedProps.model_validate(run.forwarded_props or {})
    except ValidationError as error:
        raise RequestValidationError(
            [
                {**detail, "loc": ("body", "forwardedProps", *detail["loc"])}
                for detail in error.errors()
            ]
        ) from error
    if props.source == "eval" and claims.client_id != request.app.state.evals_client_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the eval commands may run an eval"
        )
    return props


async def callers_thread(
    thread_id: str,
    claims: Annotated[Claims, Depends(verified_claims)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    engine: Annotated[AsyncEngine, Depends(database)],
) -> ThreadView:
    """One of the caller's threads with the agent; 404 when it has none by that id"""
    try:
        parsed_id = UUID(thread_id)
    except ValueError as error:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"No thread {thread_id}"
        ) from error
    found = await get_thread(engine, served.name, claims.user_id, parsed_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No thread {thread_id}")
    return found


async def runs_thread(
    run: RunAgentInput,
    claims: Annotated[Claims, Depends(verified_claims)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    engine: Annotated[AsyncEngine, Depends(database)],
) -> ThreadView:
    """The caller's thread with the agent that the run's threadId names; 404 when it
    names none of theirs"""
    return await callers_thread(run.thread_id, claims, served, engine)


async def save_message(
    message: Annotated[UserMessage | None, Depends(user_message)],
    props: Annotated[ForwardedProps, Depends(forwarded_props)],
    thread: Annotated[ThreadView, Depends(runs_thread)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    engine: Annotated[AsyncEngine, Depends(database)],
) -> str | None:
    """The message that saves the answer forwardedProps.save names as a note, none
    without it; 422 for a save on a resume, in deep research mode, on a deep research
    or refresh thread, or naming no answer of the research agent's in the thread"""
    if props.save is None:
        return None
    if (
        message is None
        or props.mode == Mode.deep_research
        or thread.kind not in (ThreadKind.general, ThreadKind.subject)
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Only a new message on a general or subject thread, outside deep research "
            "mode, saves an answer",
        )
    answer = (
        None
        if served.answer_name is None
        else await get_answer_text(engine, thread.id, served.answer_name, props.save)
    )
    if answer is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"No answer {props.save} in this thread to save",
        )
    return Template(_save_answer()).substitute(answer=untrusted("answer", answer))


async def started_run(
    run: RunAgentInput,
    claims: Annotated[Claims, Depends(verified_claims)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    message: Annotated[UserMessage | None, Depends(user_message)],
    props: Annotated[ForwardedProps, Depends(forwarded_props)],
    thread: Annotated[ThreadView, Depends(runs_thread)],
    saving: Annotated[str | None, Depends(save_message)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    engine: Annotated[AsyncEngine, Depends(database)],
    runs: Annotated[Runner, Depends(runner)],
) -> str:
    """Queues the last user message, or with forwardedProps.save the message saving
    that answer in research mode, or the resume, as a run on the thread, or finds it;
    422 for a non-UUID id or a refresh on the wrong thread, 409 for a taken id or busy
    thread"""
    try:
        canonical = str(UUID(run.run_id)) == run.run_id
    except ValueError:
        canonical = False
    if not canonical:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "A run id must be a UUID, lowercase with hyphens",
        )
    found = await get_run(engine, served.name, claims.user_id, run.run_id)
    if found is not None and found.thread_id == thread.id:
        return run.run_id
    if found is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            RunConflict(message="The run id is taken", run_id=None).model_dump(
                by_alias=True
            ),
        )
    if (thread.kind == ThreadKind.source_refresh) != (props.refresh is not None):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "A run on a source refresh thread needs forwardedProps.refresh, and no "
            "other run takes it",
        )
    turn = RunAgentInput(
        thread_id=str(thread.id),
        run_id=run.run_id,
        messages=[]
        if message is None
        else [
            UserMessage(
                id=run.run_id, content=message.content if saving is None else saving
            )
        ],
        resume=run.resume or None,
        forwarded_props={
            **props.model_dump(mode="json", exclude_none=True),
            **({} if saving is None else {"mode": Mode.research}),
            "deep_research": thread.kind == ThreadKind.deep_research,
            "subject": thread.subject,
        },
    )
    try:
        await runs.start(
            served,
            thread.id,
            claims.user_id,
            claims.client_id,
            turn,
            None if message is None else user_text(message),
            credentials.credentials,
        )
    except RunExists as error:
        if error.thread_id == thread.id:
            return run.run_id
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            RunConflict(message="The run id is taken", run_id=None).model_dump(
                by_alias=True
            ),
        ) from error
    except ThreadBusy as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            RunConflict(
                message="Another run is running on this thread",
                run_id=error.running_run_id,
            ).model_dump(by_alias=True),
        ) from error
    return run.run_id


async def callers_run(
    run_id: str,
    claims: Annotated[Claims, Depends(verified_claims)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    engine: Annotated[AsyncEngine, Depends(database)],
) -> RunView:
    """One of the caller's runs with the agent; 404 when it has none by that id"""
    found = await get_run(engine, served.name, claims.user_id, run_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No run {run_id}")
    return found


@router.post("/{agent}", response_class=EventSourceResponse)
async def run_agent(
    run_id: Annotated[str, Depends(started_run)],
    runs: Annotated[Runner, Depends(runner)],
    last_event_id: Annotated[int, Header()] = 0,
) -> AsyncIterator[ServerSentEvent]:
    """Streams the run's AG-UI events, after Last-Event-ID when sent, until it ends"""
    async with aclosing(runs.events(run_id, last_event_id)) as events:
        async for event in events:
            yield event


@router.get("/{agent}/runs/{run_id}")
async def run_status(run: Annotated[RunView, Depends(callers_run)]) -> RunView:
    """Where one of the caller's runs with the agent is"""
    return run


@router.get("/{agent}/runs/{run_id}/events", response_class=EventSourceResponse)
async def run_events(
    run: Annotated[RunView, Depends(callers_run)],
    runs: Annotated[Runner, Depends(runner)],
    last_event_id: Annotated[int, Header()] = 0,
) -> AsyncIterator[ServerSentEvent]:
    """Streams one of the caller's runs' AG-UI events, after Last-Event-ID when sent,
    until it ends"""
    async with aclosing(runs.events(run.id, last_event_id)) as events:
        async for event in events:
            yield event


@router.post(
    "/{agent}/runs/{run_id}/cancel",
    status_code=status.HTTP_202_ACCEPTED,
    response_class=Response,
)
async def cancel_run(
    run: Annotated[RunView, Depends(callers_run)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    runs: Annotated[Runner, Depends(runner)],
) -> None:
    """Ends one of the caller's runs that waits to start as cancelled, or asks the
    process working on it to cancel it; 409 when it already ended"""
    if not await runs.cancel(served.name, str(run.thread_id), run.id):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Run {run.id} already ended")


@router.post("/{agent}/threads")
async def open_thread(
    new: NewThread,
    claims: Annotated[Claims, Depends(verified_claims)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    engine: Annotated[AsyncEngine, Depends(database)],
) -> ThreadView:
    """The caller's general thread with the agent, or their thread on the subject, made
    on first use; a new thread every time for deep research"""
    return await get_or_create_thread(
        engine, served.name, claims.user_id, new.kind, new.subject
    )


@router.get("/{agent}/threads")
async def thread_list(
    claims: Annotated[Claims, Depends(verified_claims)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    engine: Annotated[AsyncEngine, Depends(database)],
    kind: ThreadKind | None = None,
    subject: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ThreadView]:
    """A page of the caller's threads with the agent, newest first, only of kind and
    on subject when given"""
    return await list_threads(
        engine, served.name, claims.user_id, kind, subject, limit, offset
    )


@router.get("/{agent}/deep-research")
async def deep_research_list(
    claims: Annotated[Claims, Depends(verified_claims)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    engine: Annotated[AsyncEngine, Depends(database)],
) -> list[DeepResearchRun]:
    """The caller's deep research with the agent that waits for them or is running,
    newest first"""
    return await list_deep_research_runs(engine, served.name, claims.user_id)


@router.get("/{agent}/threads/{thread_id}/messages")
async def thread_transcript(
    thread: Annotated[ThreadView, Depends(callers_thread)],
    engine: Annotated[AsyncEngine, Depends(database)],
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ThreadMessage]:
    """The latest messages of one of the caller's threads with the agent, oldest
    first, written before before when given"""
    return await list_thread_messages(engine, thread.id, before, limit)


@router.post(
    "/{agent}/runs/{run_id}/feedback",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def rate_answer(
    rating: AnswerRating,
    run: Annotated[RunView, Depends(callers_run)],
    claims: Annotated[Claims, Depends(verified_claims)],
    request: Request,
) -> None:
    """Records the caller's thumbs up or down, and comment, on one of their ended runs'
    answer in MLflow, replacing their earlier one; 409 while it runs, 404 without its
    trace, 503 untraced or when MLflow doesn't answer in [evals] mlflow_timeout_s"""
    evals: EvalsSettings = request.app.state.evals
    if rating.comment is not None and len(rating.comment) > evals.max_comment_chars:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"A comment holds at most {evals.max_comment_chars} characters",
        )
    if run.status == RunStatus.running:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Run {run.id} has no answer to rate yet"
        )
    try:
        await rate_run(
            run.id,
            str(claims.user_id),
            rating.rating == "up",
            rating.comment,
            evals.mlflow_timeout_s,
        )
    except (RunsNotTraced, MlflowUnreachable) as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error
    except TraceNotFound as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
