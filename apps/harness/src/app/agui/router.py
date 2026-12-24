from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from ag_ui.core import ResumeEntry, RunAgentInput, UserMessage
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
from langchain.agents.middleware.human_in_the_loop import (
    Action,
    ApproveDecision,
    EditDecision,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pydantic.alias_generators import to_camel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.enums import Mode
from src.agents.zumi.approval_actions import action
from src.agents.zumi.approval_choices import always_allow
from src.agents.zumi.approval_reply import says_yes
from src.app.agui.events import user_text
from src.app.agui.runner import Runner
from src.app.agui.served_agent import ServedAgent
from src.app.auth import bearer, verified_claims
from src.app.preferences import get_preferences
from src.app.schemas import Claims
from src.core.config import EvalsSettings
from src.features.approvals.errors import ApprovalNotWaiting
from src.features.approvals.repository import list_waiting_approvals
from src.features.approvals.schemas import ApprovalChoice
from src.features.runs.enums import Delivery, RunStatus, ThreadKind
from src.features.runs.errors import RunExists, RunNotQueued, ThreadBusy
from src.features.runs.repository import (
    get_answer_text,
    get_or_create_thread,
    get_run,
    get_thread,
    list_deep_research_progress,
    list_thread_messages,
    list_threads,
    update_queued_message,
)
from src.features.runs.schemas import (
    DeepResearchProgress,
    MessageRead,
    RunRead,
    ThreadRead,
)
from src.infrastructure import MlflowUnreachable, RunsNotTraced, TraceNotFound, rate_run
from src.shared.background_work.enums import BackgroundWork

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
    """What the conversation is for, which decides the agent it is with"""

    subject: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        pattern=r"^[^/\\\p{Cc}\p{Zl}\p{Zp}.][^/\\\p{Cc}\p{Zl}\p{Zp}]*$",
    )
    """The wiki folder a note thread is about, one folder name with no slash, control
    character or leading dot, or the BackgroundWork a background thread is for"""

    @model_validator(mode="after")
    def subject_fits_the_kind(self) -> Self:
        """Refuses a note or background thread without a subject, one on another kind,
        and a background thread for work the harness doesn't have"""
        if (self.kind in (ThreadKind.note, ThreadKind.background)) != (
            self.subject is not None
        ):
            raise ValueError(
                "A note or background thread needs a subject, and no other kind has one"
            )
        if self.kind == ThreadKind.background and self.subject not in BackgroundWork:
            raise ValueError("A background thread's subject is the work it is for")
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

    refresh: UUID | None = None
    """The cited source a run on a source refresh thread refreshes, given on those
    threads only"""

    source: Literal["real", "eval", "schedule"] = "real"
    """What started the run: the user, a due job or source refresh, or an eval command,
    whose traces stay out of the online judges and the review queue"""

    timezone: str | None = Field(
        default=None, max_length=64, pattern=r"^[A-Za-z0-9_+/-]+$"
    )
    """The IANA name of the timezone the user is in, such as Europe/Paris"""

    save: str | None = Field(default=None, min_length=1)
    """The id of an earlier answer of the research agent's in the thread to save as a
    note in the user's wiki"""

    approval: str | None = Field(default=None, max_length=64)
    """The action waiting for the user that they were shown when they sent the
    message, which a plain yes allows and any other message turns down"""

    open_note: str | None = Field(
        default=None, max_length=1024, pattern=r"^[^\p{Cc}\p{Zl}\p{Zp}]+\.md$"
    )
    """The wiki page the user has open beside a subject chat, as its path from the
    wiki's root"""


class Allow(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    type: Literal["approve"]
    """The user lets the action run as shown"""

    always: bool = False
    """Whether every later call of the tool may run without asking"""


class AllowEdited(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    type: Literal["edit"]
    """The user lets the action run with their changes"""

    args: dict[str, JsonValue]
    """What the tool is called with instead"""


class Deny(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    type: Literal["reject"]
    """The user says no"""


class Choose(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    type: Literal["choose"]
    """The user answers what the account's provider asked them"""

    choice: str
    """The value of the provider's choice they picked"""


_APPROVAL_ANSWER: TypeAdapter[Allow | AllowEdited | Deny | Choose] = TypeAdapter(
    Annotated[Allow | AllowEdited | Deny | Choose, Field(discriminator="type")]
)
"""How a user answers an action that waits for them"""


class Answers(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    resume: list[ResumeEntry]
    """The answer to each interrupt, as the agent's graph takes it"""

    always_allowed: frozenset[str] = frozenset()
    """The tools the user allows from now on"""


def database(request: Request) -> async_sessionmaker[AsyncSession]:
    """Sessions on the harness's tables"""
    return request.app.state.sessions


def runner(request: Request) -> Runner:
    """What works on agents' runs in this process"""
    return request.app.state.runner


def _chosen(choice: ApprovalChoice) -> dict[str, str]:
    """The answer the graph takes for the provider's choice the user picked"""
    return {
        "type": "reject" if choice.kind == "deny" else "approve",
        "choice": choice.value,
    }


def _no_longer_waits() -> dict[str, str | None]:
    """The body of the 409 for an answer to an action that was already settled"""
    return RunConflict(
        message="The action no longer waits for an answer", run_id=None
    ).model_dump(by_alias=True)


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
    if props.source == "eval" and claims.client_id != request.app.state.evals_client_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the eval commands may run an eval"
        )
    return props


async def callers_thread(
    thread_id: str,
    claims: Annotated[Claims, Depends(verified_claims)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
) -> ThreadRead:
    """One of the caller's threads; 404 when it has none by that id"""
    try:
        parsed_id = UUID(thread_id)
    except ValueError as error:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"No thread {thread_id}"
        ) from error
    found = await get_thread(sessions, claims.user_id, parsed_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No thread {thread_id}")
    return found


async def runs_thread(
    run: RunAgentInput,
    claims: Annotated[Claims, Depends(verified_claims)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
) -> ThreadRead:
    """The caller's thread that the run's threadId names; 404 when it names none of
    theirs"""
    return await callers_thread(run.thread_id, claims, sessions)


def served_agent(
    thread: Annotated[ThreadRead, Depends(runs_thread)], request: Request
) -> ServedAgent:
    """The agent that runs on the thread's kind"""
    return request.app.state.agents[thread.kind]


async def answers(
    run: RunAgentInput,
    claims: Annotated[Claims, Depends(verified_claims)],
    message: Annotated[UserMessage | None, Depends(user_message)],
    props: Annotated[ForwardedProps, Depends(forwarded_props)],
    thread: Annotated[ThreadRead, Depends(runs_thread)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    request: Request,
) -> Answers:
    """The user's answers to what waits for them: the run's resume, or a yes to the
    action they were shown when the whole message is one; none otherwise. A run sent
    again keeps its resume, unchecked. 422 for an
    answer an action doesn't take, 409 for one to an action that no longer waits"""
    if not served.asks_approval or await get_run(sessions, claims.user_id, run.run_id):
        return Answers(resume=run.resume or [])
    async with sessions() as session:
        waiting = await list_waiting_approvals(
            session, thread.id, request.app.state.approvals.expires_after
        )
    if message is not None:
        shown = (
            waiting.get(props.approval)
            if props.approval is not None
            and isinstance(message.content, str)
            and says_yes(message.content)
            else None
        )
        if shown is None:
            return Answers(resume=[])
        yes = (
            ApproveDecision(type="approve")
            if shown.question is None
            else next(
                (
                    _chosen(choice)
                    for choice in shown.question.choices
                    if choice.kind == "once"
                ),
                None,
            )
        )
        if yes is None:
            return Answers(resume=[])
        return Answers(
            resume=[ResumeEntry(interrupt_id=shown.id, status="resolved", payload=yes)]
        )
    resume: list[ResumeEntry] = []
    always: set[str] = set()
    for entry in run.resume or []:
        shown = waiting.get(entry.interrupt_id)
        if shown is None:
            raise HTTPException(status.HTTP_409_CONFLICT, _no_longer_waits())
        try:
            answer = _APPROVAL_ANSWER.validate_python(entry.payload)
        except ValidationError as error:
            raise RequestValidationError(error.errors()) from error
        if isinstance(answer, Choose) or shown.question is not None:
            picked = next(
                (
                    choice
                    for choice in (shown.question.choices if shown.question else ())
                    if isinstance(answer, Choose) and choice.value == answer.choice
                ),
                None,
            )
            if picked is None:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    f"{shown.tool} doesn't wait for that answer",
                )
            resume.append(entry.model_copy(update={"payload": _chosen(picked)}))
            continue
        if isinstance(answer, Allow) and answer.always:
            if not action(shown.tool).can_always_allow:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    f"{shown.tool} asks every time",
                )
            always.add(shown.tool)
        resume.append(
            entry.model_copy(
                update={
                    "payload": EditDecision(
                        type="edit",
                        edited_action=Action(name=shown.tool, args=answer.args),
                    )
                    if isinstance(answer, AllowEdited)
                    else {"type": answer.type}
                }
            )
        )
    return Answers(resume=resume, always_allowed=frozenset(always))


async def answer_to_save(
    message: Annotated[UserMessage | None, Depends(user_message)],
    props: Annotated[ForwardedProps, Depends(forwarded_props)],
    thread: Annotated[ThreadRead, Depends(runs_thread)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
) -> str | None:
    """The text of the answer forwardedProps.save names, none without it; 422 for a
    save on a resume, in deep research mode, on a research or refresh thread, or
    naming no answer of the research agent's in the thread"""
    if props.save is None:
        return None
    if (
        message is None
        or props.mode == Mode.deep_research
        or thread.kind not in (ThreadKind.general, ThreadKind.note)
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Only a new message on a general or note thread, outside deep research "
            "mode, saves an answer",
        )
    answer = (
        None
        if served.answer_name is None
        else await get_answer_text(sessions, thread.id, served.answer_name, props.save)
    )
    if answer is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"No answer {props.save} in this thread to save",
        )
    return answer


async def started_run(
    run: RunAgentInput,
    claims: Annotated[Claims, Depends(verified_claims)],
    served: Annotated[ServedAgent, Depends(served_agent)],
    message: Annotated[UserMessage | None, Depends(user_message)],
    props: Annotated[ForwardedProps, Depends(forwarded_props)],
    thread: Annotated[ThreadRead, Depends(runs_thread)],
    saving: Annotated[str | None, Depends(answer_to_save)],
    answered: Annotated[Answers, Depends(answers)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    runs: Annotated[Runner, Depends(runner)],
    request: Request,
) -> str:
    """Queues the last user message, in research mode with the answer to save when
    forwardedProps.save names one, or the resume, as a run on the thread, or finds it;
    a message sent while another run holds the thread waits behind it as the caller's
    follow_up preference says, a scheduled job's always queued. 422 for a non-UUID id
    or a refresh on the wrong thread, 409 for a taken id or a resume on a busy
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
    found = await get_run(sessions, claims.user_id, run.run_id)
    if found is not None and found.thread_id == thread.id:
        return run.run_id
    if found is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            RunConflict(message="The run id is taken", run_id=None).model_dump(
                by_alias=True
            ),
        )
    if (
        thread.subject == BackgroundWork.source_refresh
        and thread.kind == ThreadKind.background
    ) != (props.refresh is not None):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "A run on a source refresh thread needs forwardedProps.refresh, and no "
            "other run takes it",
        )
    turn = RunAgentInput(
        thread_id=str(thread.id),
        run_id=run.run_id,
        messages=[]
        if message is None or answered.resume
        else [UserMessage(id=run.run_id, content=message.content)],
        resume=answered.resume or None,
        forwarded_props={
            **props.model_dump(mode="json", exclude_none=True),
            **({} if saving is None else {"mode": Mode.research}),
            "deep_research": thread.kind == ThreadKind.research,
            "subject": thread.subject if thread.kind == ThreadKind.note else None,
            "open_note": props.open_note,
            "answer_to_save": saving,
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
            Delivery.queue
            if props.source == "schedule"
            else (
                await get_preferences(request.app.state.learner_store, claims.user_id)
            ).follow_up,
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
    except ApprovalNotWaiting as error:
        raise HTTPException(status.HTTP_409_CONFLICT, _no_longer_waits()) from error
    except ThreadBusy as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            RunConflict(
                message="Another run is running on this thread",
                run_id=error.running_run_id,
            ).model_dump(by_alias=True),
        ) from error
    for tool in answered.always_allowed:
        await always_allow(request.app.state.learner_store, claims.user_id, tool)
    return run.run_id


async def callers_run(
    run_id: str,
    claims: Annotated[Claims, Depends(verified_claims)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
) -> RunRead:
    """One of the caller's runs; 404 when it has none by that id"""
    found = await get_run(sessions, claims.user_id, run_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No run {run_id}")
    return found


async def runs_agent(
    run: Annotated[RunRead, Depends(callers_run)],
    claims: Annotated[Claims, Depends(verified_claims)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    request: Request,
) -> ServedAgent:
    """The agent that runs on the run's thread"""
    thread = await callers_thread(str(run.thread_id), claims, sessions)
    return request.app.state.agents[thread.kind]


@router.post("/runs", response_class=EventSourceResponse)
async def run_agent(
    run_id: Annotated[str, Depends(started_run)],
    runs: Annotated[Runner, Depends(runner)],
    last_event_id: Annotated[int, Header()] = 0,
) -> AsyncIterator[ServerSentEvent]:
    """Streams the run's AG-UI events, after Last-Event-ID when sent, until it ends"""
    async with aclosing(runs.events(run_id, last_event_id)) as events:
        async for event in events:
            yield event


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
    async with aclosing(runs.events(run.id, last_event_id)) as events:
        async for event in events:
            yield event


@router.post(
    "/runs/{run_id}/cancel",
    status_code=status.HTTP_202_ACCEPTED,
    response_class=Response,
)
async def cancel_run(
    run: Annotated[RunRead, Depends(callers_run)],
    served: Annotated[ServedAgent, Depends(runs_agent)],
    runs: Annotated[Runner, Depends(runner)],
) -> None:
    """Ends one of the caller's runs that is queued or waits to start as cancelled, or
    asks the process working on it to cancel it; 409 when it already ended"""
    if not await runs.cancel(served.name, str(run.thread_id), run.id):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Run {run.id} already ended")


@router.put(
    "/runs/{run_id}/message",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def edit_queued_message(
    message: UserMessage,
    run: Annotated[RunRead, Depends(callers_run)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
) -> None:
    """Replaces the message of one of the caller's queued runs; 409 once it left the
    queue"""
    try:
        await update_queued_message(sessions, run.id, message, user_text(message))
    except RunNotQueued as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Run {run.id} is no longer queued"
        ) from error


@router.delete(
    "/runs/{run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def delete_queued_message(
    run: Annotated[RunRead, Depends(callers_run)],
    served: Annotated[ServedAgent, Depends(runs_agent)],
    runs: Annotated[Runner, Depends(runner)],
) -> None:
    """Deletes the message of one of the caller's queued runs, which ends as
    cancelled; 409 once it left the queue"""
    try:
        await runs.delete_queued(served.name, run.id)
    except RunNotQueued as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Run {run.id} is no longer queued"
        ) from error


@router.post(
    "/runs/{run_id}/send-now",
    status_code=status.HTTP_202_ACCEPTED,
    response_class=Response,
)
async def send_queued_message_now(
    run: Annotated[RunRead, Depends(callers_run)],
    served: Annotated[ServedAgent, Depends(runs_agent)],
    runs: Annotated[Runner, Depends(runner)],
) -> None:
    """Cancels the run holding the thread of one of the caller's queued runs, which
    then runs before the thread's other queued runs; 409 once it left the queue"""
    try:
        await runs.send_now(served.name, str(run.thread_id), run.id)
    except RunNotQueued as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Run {run.id} is no longer queued"
        ) from error


@router.post("/threads")
async def open_thread(
    new: NewThread,
    claims: Annotated[Claims, Depends(verified_claims)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    request: Request,
) -> ThreadRead:
    """The caller's thread of the kind, on the subject for a note thread, made on first
    use; a new thread every time for research; 422 for a kind no agent runs on"""
    if new.kind not in request.app.state.agents:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"No agent runs on a {new.kind} thread",
        )
    return await get_or_create_thread(sessions, claims.user_id, new.kind, new.subject)


@router.get("/threads")
async def thread_list(
    claims: Annotated[Claims, Depends(verified_claims)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    kind: ThreadKind | None = None,
    subject: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ThreadRead]:
    """A page of the caller's threads, newest first, only of kind and on subject when
    given"""
    return await list_threads(sessions, claims.user_id, kind, subject, limit, offset)


@router.get("/deep-research")
async def deep_research_list(
    claims: Annotated[Claims, Depends(verified_claims)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
) -> list[DeepResearchProgress]:
    """The caller's deep research that waits for them or is running, newest first"""
    return await list_deep_research_progress(sessions, claims.user_id)


@router.get("/threads/{thread_id}/messages")
async def thread_transcript(
    thread: Annotated[ThreadRead, Depends(callers_thread)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[MessageRead]:
    """The latest messages of one of the caller's threads, oldest first, written before
    before when given"""
    return await list_thread_messages(sessions, thread.id, before, limit)


@router.post(
    "/runs/{run_id}/feedback",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def rate_answer(
    rating: AnswerRating,
    run: Annotated[RunRead, Depends(callers_run)],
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
