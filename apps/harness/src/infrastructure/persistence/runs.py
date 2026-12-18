from collections.abc import Collection
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from ag_ui.core import (
    BaseEvent,
    EventType,
    RunAgentInput,
    RunStartedEvent,
)
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import (
    Row,
    Text,
    and_,
    case,
    cast,
    delete,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.infrastructure.persistence.enums import (
    MessageRole,
    RunChannel,
    RunErrorCode,
    RunStatus,
    ThreadKind,
)
from src.infrastructure.persistence.tables import (
    messages,
    quiz_citations,
    quizzes,
    research_reads,
    research_source_versions,
    run_events,
    run_model_usage,
    run_owners,
    run_tool_usage,
    runs,
    task_notifications,
    threads,
)
from src.infrastructure.persistence.types import (
    DeepResearchRun,
    EndedRun,
    LatestRun,
    ModelTokens,
    ParentThread,
    PendingRun,
    ProviderCalls,
    RunEnd,
    RunView,
    StaleRun,
    ThreadMessage,
    ThreadView,
    UnreadableRun,
)


class RunExists(Exception):
    def __init__(self, thread_id: UUID) -> None:
        """Names the thread the run with the same id is on"""
        super().__init__(f"the run already exists on thread {thread_id}")
        self.thread_id = thread_id


class RunLost(Exception):
    def __init__(self, run_id: str) -> None:
        """Names the run this process no longer owns, or that already ended"""
        super().__init__(f"run {run_id} is no longer this process's to run")
        self.run_id = run_id


class NothingOwed(Exception):
    def __init__(self, thread_id: UUID) -> None:
        """Names the thread a wake found no news owed to"""
        super().__init__(f"no news is owed to thread {thread_id}")
        self.thread_id = thread_id


class ThreadBusy(Exception):
    def __init__(self, running_run_id: str | None, client_id: str | None) -> None:
        """Names the run already running on the thread and the client that sent it"""
        super().__init__(f"run {running_run_id} is already running on this thread")
        self.running_run_id = running_run_id
        self.client_id = client_id


class RecordedEvent(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The event's row id, which orders a run's events"""

    data: str
    """The AG-UI event as JSON"""


class Heartbeat(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    lost: frozenset[str]
    """The running runs this process no longer owns"""

    cancel_requested: frozenset[str]
    """The owner's running runs someone asked to cancel"""


_ACTIVE = (RunStatus.registering, RunStatus.pending, RunStatus.running)
"""The statuses of a run that hasn't ended, of which a thread has at most one"""

SOURCES_CITED = "sources_cited"
"""The custom event the research agent sends when it ends, listing the snapshot ids
its answers and the wiki's pages cite, which the run records but never sends and
its end marks cited"""

_SOURCES_CITED_EVENT = and_(
    run_events.c.type == EventType.CUSTOM,
    run_events.c.event["name"].astext == SOURCES_CITED,
)
"""Whether a run event is a sources_cited event"""

_THREAD_VIEW = (threads.c.id, threads.c.kind, threads.c.subject, threads.c.created_at)
"""The columns a ThreadView reads"""

_RUN_VIEW = (
    runs.c.id,
    runs.c.thread_id,
    runs.c.status,
    runs.c.error_code,
    runs.c.error,
    runs.c.created_at,
    runs.c.first_token_at,
    runs.c.finished_at,
)
"""The columns a RunView reads"""


async def get_or_create_thread(
    engine: AsyncEngine,
    user_id: UUID,
    kind: ThreadKind,
    subject: str | None,
    parent_thread_id: UUID | None = None,
    thread_id: UUID | None = None,
) -> ThreadView:
    """The user's general, note or source refresh thread, made on first use; for a
    research thread, the one with thread_id, made on first use, or else a new one,
    started from parent_thread_id when given"""
    async with engine.begin() as connection:
        thread = (
            await connection.execute(
                upsert(threads)
                .values(
                    id=thread_id or func.gen_random_uuid(),
                    user_id=user_id,
                    kind=kind,
                    subject=subject,
                    parent_thread_id=parent_thread_id,
                )
                .on_conflict_do_nothing()
                .returning(*_THREAD_VIEW)
            )
        ).first() or (
            await connection.execute(
                select(*_THREAD_VIEW).where(
                    threads.c.user_id == user_id,
                    threads.c.kind == kind,
                    threads.c.subject.is_not_distinct_from(subject),
                    true() if thread_id is None else threads.c.id == thread_id,
                )
            )
        ).one()
    return ThreadView.model_validate(thread._asdict())


async def get_thread(
    engine: AsyncEngine, kinds: Collection[ThreadKind], user_id: UUID, thread_id: UUID
) -> ThreadView | None:
    """The thread, when it is the user's and of one of kinds"""
    async with engine.connect() as connection:
        thread = (
            await connection.execute(
                select(*_THREAD_VIEW).where(
                    threads.c.id == thread_id,
                    threads.c.kind.in_(kinds),
                    threads.c.user_id == user_id,
                )
            )
        ).first()
    return None if thread is None else ThreadView.model_validate(thread._asdict())


async def get_thread_user(engine: AsyncEngine, thread_id: UUID) -> UUID:
    """The user the thread belongs to"""
    async with engine.connect() as connection:
        return await connection.scalar(
            select(threads.c.user_id).where(threads.c.id == thread_id)
        )


async def list_model_tokens(
    engine: AsyncEngine, user_id: UUID, since: datetime
) -> list[ModelTokens]:
    """The tokens the user's runs created since since read and wrote, by model"""
    async with engine.connect() as connection:
        found = await connection.execute(
            select(
                run_model_usage.c.model,
                func.sum(run_model_usage.c.input_tokens).label("input_tokens"),
                func.sum(run_model_usage.c.output_tokens).label("output_tokens"),
            )
            .join(runs, runs.c.id == run_model_usage.c.run_id)
            .join(threads, threads.c.id == runs.c.thread_id)
            .where(threads.c.user_id == user_id, runs.c.created_at >= since)
            .group_by(run_model_usage.c.model)
        )
    return [ModelTokens.model_validate(row._asdict()) for row in found]


async def list_provider_calls(
    engine: AsyncEngine, user_id: UUID, since: datetime
) -> list[ProviderCalls]:
    """The tool calls the user's runs created since since made, by the provider that
    answered them, leaving out calls no provider answered"""
    async with engine.connect() as connection:
        found = await connection.execute(
            select(
                run_tool_usage.c.provider,
                func.sum(run_tool_usage.c.calls).label("calls"),
            )
            .join(runs, runs.c.id == run_tool_usage.c.run_id)
            .join(threads, threads.c.id == runs.c.thread_id)
            .where(
                threads.c.user_id == user_id,
                runs.c.created_at >= since,
                run_tool_usage.c.provider.is_not(None),
            )
            .group_by(run_tool_usage.c.provider)
        )
    return [ProviderCalls.model_validate(row._asdict()) for row in found]


_ANSWERED = and_(
    messages.c.run_id == runs.c.id, messages.c.role == MessageRole.assistant
)
"""Joins a run to the agent's final answer, when it finished with one"""

_LATEST_RUN = (
    runs.c.id,
    runs.c.status,
    runs.c.error_code,
    messages.c.content.label("answer"),
    exists()
    .where(
        run_events.c.run_id == runs.c.id,
        run_events.c.type == EventType.CUSTOM,
        run_events.c.event["name"].astext == "deep_research_discarded",
    )
    .label("discarded"),
)
"""The columns a LatestRun reads, from runs joined to their answers"""


async def get_latest_run(engine: AsyncEngine, thread_id: UUID) -> LatestRun:
    """The latest run of a thread that has one, but a refused resume, with the
    agent's answer when it finished with one and whether it sent
    deep_research_discarded"""
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(*_LATEST_RUN)
                .outerjoin(messages, _ANSWERED)
                .where(
                    runs.c.thread_id == thread_id,
                    runs.c.error_code.is_distinct_from(RunErrorCode.invalid_resume),
                )
                .order_by(runs.c.created_at.desc())
                .limit(1)
            )
        ).one()
    return LatestRun.model_validate(row._asdict())


async def list_owed_parents(
    engine: AsyncEngine, kinds: Collection[ThreadKind], max_wake_attempts: int
) -> list[ParentThread]:
    """The threads of one of kinds owed news no wake claimed, and fewer than
    max_wake_attempts wakes failed with, of how a run of a thread they started ended,
    the one owed longest first"""
    task = threads.alias()
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                select(threads.c.id, threads.c.kind, threads.c.user_id)
                .select_from(task_notifications)
                .join(runs, runs.c.id == task_notifications.c.run_id)
                .join(task, task.c.id == runs.c.thread_id)
                .join(threads, threads.c.id == task.c.parent_thread_id)
                .where(
                    threads.c.kind.in_(kinds),
                    task_notifications.c.claimed_by.is_(None),
                    task_notifications.c.wake_attempts < max_wake_attempts,
                )
                .group_by(threads.c.id)
                .order_by(func.min(runs.c.created_at))
            )
        ).all()
    return [ParentThread.model_validate(row._asdict()) for row in rows]


async def delete_task_notifications(
    engine: AsyncEngine, run_ids: Collection[str]
) -> None:
    """Forgets the news of how the runs and the runs before them on their threads
    ended, which their parent threads' agents heard"""
    heard = runs.alias()
    async with engine.begin() as connection:
        await connection.execute(
            delete(task_notifications).where(
                task_notifications.c.run_id == runs.c.id,
                runs.c.thread_id == heard.c.thread_id,
                runs.c.created_at <= heard.c.created_at,
                heard.c.id.in_(run_ids),
            )
        )


async def list_deep_research_runs(
    engine: AsyncEngine, kinds: Collection[ThreadKind], user_id: UUID
) -> list[DeepResearchRun]:
    """The user's research threads, when kinds holds research, whose latest run waits
    for them, waits to start or is running, newest first, each with its latest
    question, asked by the latest run with the user's text, and the progress the runs
    since sent last"""
    latest = (
        select(runs.c.id, runs.c.status)
        .where(runs.c.thread_id == threads.c.id)
        .order_by(runs.c.created_at.desc())
        .limit(1)
        .lateral()
    )
    asked = (
        select(messages.c.content, runs.c.created_at)
        .select_from(messages)
        .join(runs, runs.c.id == messages.c.run_id)
        .where(
            messages.c.thread_id == threads.c.id,
            messages.c.role == MessageRole.user,
        )
        .order_by(messages.c.created_at.desc())
        .limit(1)
        .lateral()
    )
    progress = (
        select(run_events.c.event["value"])
        .select_from(run_events)
        .join(runs, runs.c.id == run_events.c.run_id)
        .where(
            runs.c.thread_id == threads.c.id,
            runs.c.created_at >= asked.c.created_at,
            run_events.c.type == EventType.CUSTOM,
            run_events.c.event["name"].astext == "deep_research_progress",
        )
        .order_by(run_events.c.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                select(
                    threads.c.id,
                    latest.c.id.label("run_id"),
                    latest.c.status,
                    asked.c.content.label("question"),
                    func.extract("epoch", func.now() - asked.c.created_at).label(
                        "elapsed_s"
                    ),
                    progress.label("progress"),
                )
                .select_from(threads)
                .join(latest, true())
                .join(asked, true())
                .where(
                    threads.c.kind.in_(kinds),
                    threads.c.user_id == user_id,
                    threads.c.kind == ThreadKind.research,
                    latest.c.status.in_(
                        [
                            RunStatus.registering,
                            RunStatus.pending,
                            RunStatus.running,
                            RunStatus.interrupted,
                        ]
                    ),
                )
                .order_by(threads.c.created_at.desc())
            )
        ).all()
    return [
        DeepResearchRun(
            thread_id=row.id,
            run_id=row.run_id,
            status="awaiting_approval"
            if row.status == RunStatus.interrupted
            else row.status,
            question=row.question,
            elapsed_s=float(row.elapsed_s),
            steps=None if row.progress is None else len(row.progress["steps"]),
            steps_done=None
            if row.progress is None
            else sum(step["status"] != "open" for step in row.progress["steps"]),
            round=None if row.progress is None else row.progress["round"],
            max_rounds=None if row.progress is None else row.progress["maxRounds"],
            note=None if row.progress is None else row.progress["note"],
        )
        for row in rows
    ]


async def list_threads(
    engine: AsyncEngine,
    kinds: Collection[ThreadKind],
    user_id: UUID,
    kind: ThreadKind | None,
    subject: str | None,
    limit: int,
    offset: int,
) -> list[ThreadView]:
    """A page of the user's threads of kinds, newest first: limit of them after
    skipping offset, only of kind and on subject when given"""
    query = (
        select(*_THREAD_VIEW)
        .where(threads.c.kind.in_(kinds), threads.c.user_id == user_id)
        .order_by(threads.c.created_at.desc(), threads.c.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if kind is not None:
        query = query.where(threads.c.kind == kind)
    if subject is not None:
        query = query.where(threads.c.subject == subject)
    async with engine.connect() as connection:
        rows = (await connection.execute(query)).all()
    return [ThreadView.model_validate(row._asdict()) for row in rows]


async def _insert_event(
    connection: AsyncConnection, run_id: str, agent: str, event: BaseEvent
) -> int:
    """Appends the event to the run's events and returns its id"""
    recorded = await connection.execute(
        insert(run_events)
        .values(
            run_id=run_id,
            agent=agent,
            event=event.model_dump(mode="json", by_alias=True),
        )
        .returning(run_events.c.id)
    )
    return recorded.scalar_one()


async def create_run(
    engine: AsyncEngine,
    thread: UUID,
    client_id: str,
    turn: RunAgentInput,
    user_text: str | None,
    status: RunStatus,
    agent: str,
    started: RunStartedEvent,
    max_wake_attempts: int | None = None,
) -> None:
    """Records client_id's turn as a run with status, registering or pending, with its
    first event and user text, if any, claiming, when max_wake_attempts is given, the
    news owed to the thread
    that no wake claimed and fewer than max_wake_attempts wakes failed with; raises
    RunExists for a known run id, ThreadBusy for a busy thread and NothingOwed for a
    claim that finds no news"""
    try:
        async with engine.begin() as connection:
            await connection.execute(
                insert(runs).values(
                    id=turn.run_id,
                    thread_id=thread,
                    client_id=client_id,
                    status=status,
                    input=turn.model_dump(mode="json", by_alias=True),
                )
            )
            if max_wake_attempts is not None:
                task = threads.alias()
                claimed = await connection.scalar(
                    update(task_notifications)
                    .where(
                        task_notifications.c.claimed_by.is_(None),
                        task_notifications.c.wake_attempts < max_wake_attempts,
                        task_notifications.c.run_id == runs.c.id,
                        runs.c.thread_id == task.c.id,
                        task.c.parent_thread_id == thread,
                    )
                    .values(claimed_by=turn.run_id)
                    .returning(task_notifications.c.run_id)
                )
                if claimed is None:
                    raise NothingOwed(thread)
            if user_text is not None:
                await connection.execute(
                    insert(messages).values(
                        id=uuid4(),
                        thread_id=thread,
                        run_id=turn.run_id,
                        role=MessageRole.user,
                        content=user_text,
                    )
                )
            await _insert_event(connection, turn.run_id, agent, started)
    except IntegrityError as error:
        async with engine.connect() as connection:
            existing = await connection.scalar(
                select(runs.c.thread_id).where(runs.c.id == turn.run_id)
            )
            if existing is not None:
                raise RunExists(existing) from error
            if error.orig.diag.constraint_name != "ix_runs_running_thread_id":
                raise
            running = (
                await connection.execute(
                    select(runs.c.id, runs.c.client_id).where(
                        runs.c.thread_id == thread,
                        runs.c.status.in_(_ACTIVE),
                    )
                )
            ).first()
            raise ThreadBusy(
                None if running is None else running.id,
                None if running is None else running.client_id,
            ) from error


async def _notify(
    connection: AsyncConnection, channel: RunChannel, run_id: str
) -> None:
    """Tells every process listening on the schema's channel about the run, once the
    transaction commits"""
    await connection.execute(
        select(
            func.pg_notify(func.concat(func.current_schema(), f".{channel}"), run_id)
        )
    )


async def notify_run_pending(engine: AsyncEngine, run_id: str) -> None:
    """Tells every process listening that the run waits for a free worker"""
    async with engine.begin() as connection:
        await _notify(connection, RunChannel.pending, run_id)


async def update_run_registered(engine: AsyncEngine, run_id: str) -> bool:
    """Moves the run from registering to pending; whether it was still registering"""
    async with engine.begin() as connection:
        return (
            await connection.scalar(
                update(runs)
                .where(runs.c.id == run_id, runs.c.status == RunStatus.registering)
                .values(status=RunStatus.pending)
                .returning(runs.c.id)
            )
            is not None
        )


async def create_run_event(
    connection: AsyncConnection, run_id: str, owner: str, agent: str, event: BaseEvent
) -> int:
    """Appends the event to the run's events in a transaction of its own and returns
    its id; raises RunLost unless owner holds the run and it is running"""
    async with connection.begin():
        held = await connection.scalar(
            select(runs.c.id)
            .join(run_owners, run_owners.c.run_id == runs.c.id)
            .where(
                runs.c.id == run_id,
                run_owners.c.owner == owner,
                runs.c.status == RunStatus.running,
            )
            .with_for_update(of=[runs, run_owners], read=True)
        )
        if held is None:
            raise RunLost(run_id)
        event_id = await _insert_event(connection, run_id, agent, event)
        await _notify(connection, RunChannel.events, run_id)
        return event_id


async def update_run_end(
    connection: AsyncConnection,
    run_id: str,
    owner: str | None,
    agent: str,
    end: RunEnd,
) -> EndedRun | None:
    """Ends the run in one transaction with its terminal event, answer and usage, its
    reads of the snapshots its sources_cited events list or its quizzes cite marked
    cited, and the news its
    thread's parent thread is owed, if any and unless LangGraph refused
    its resume: only while owner holds the run and it is running, or, with no owner,
    while it is registering or pending. The news a wake run claimed and its agent
    hasn't heard is dropped once it finished, and is owed again otherwise, counting the
    wake as failed with it when it ended as an error. Says which client sent the run it
    ended and whether it was still registering, or None when it ended none"""
    run = select(runs.c.thread_id, runs.c.status, runs.c.client_id).where(
        runs.c.id == run_id
    )
    async with connection.begin():
        ended = (
            await connection.execute(
                run.with_for_update(of=runs)
                if owner is None
                else run.join(
                    run_owners,
                    and_(run_owners.c.run_id == runs.c.id, run_owners.c.owner == owner),
                ).with_for_update(of=[runs, run_owners])
            )
        ).first()
        if ended is None or (
            ended.status not in (RunStatus.registering, RunStatus.pending)
            if owner is None
            else ended.status != RunStatus.running
        ):
            return None
        await connection.execute(
            update(runs)
            .where(runs.c.id == run_id)
            .values(
                status=end.status,
                error_code=end.error_code,
                error=end.error,
                first_token_at=end.first_token_at,
                finished_at=end.finished_at,
            )
        )
        await connection.execute(
            delete(run_owners).where(run_owners.c.run_id == run_id)
        )
        claimed = task_notifications.c.claimed_by == run_id
        if end.status == RunStatus.finished:
            await connection.execute(delete(task_notifications).where(claimed))
        else:
            await connection.execute(
                update(task_notifications)
                .where(claimed)
                .values(
                    claimed_by=None,
                    wake_attempts=task_notifications.c.wake_attempts
                    + (1 if end.status == RunStatus.error else 0),
                )
            )
        if end.error_code != RunErrorCode.invalid_resume:
            await connection.execute(
                insert(task_notifications).from_select(
                    ["run_id"],
                    select(literal(run_id, Text)).where(
                        threads.c.id == ended.thread_id,
                        threads.c.parent_thread_id.is_not(None),
                    ),
                )
            )
        await connection.execute(
            update(research_reads)
            .where(
                research_reads.c.run_id == run_id,
                research_source_versions.c.source_id == research_reads.c.source_id,
                research_source_versions.c.version == research_reads.c.version,
                or_(
                    research_source_versions.c.snapshot_id.in_(
                        select(
                            func.jsonb_array_elements_text(run_events.c.event["value"])
                        ).where(run_events.c.run_id == run_id, _SOURCES_CITED_EVENT)
                    ),
                    exists().where(
                        quiz_citations.c.source_id == research_reads.c.source_id,
                        quiz_citations.c.version == research_reads.c.version,
                        quizzes.c.id == quiz_citations.c.quiz_id,
                        quizzes.c.run_id == run_id,
                    ),
                ),
            )
            .values(cited=True)
        )
        if end.answer:
            await connection.execute(
                insert(messages).values(
                    id=uuid4(),
                    thread_id=ended.thread_id,
                    run_id=run_id,
                    role=MessageRole.assistant,
                    content=end.answer,
                )
            )
        if end.model_usage:
            await connection.execute(
                insert(run_model_usage),
                [{"run_id": run_id, **usage.model_dump()} for usage in end.model_usage],
            )
        if end.tool_usage:
            await connection.execute(
                insert(run_tool_usage),
                [{"run_id": run_id, **usage.model_dump()} for usage in end.tool_usage],
            )
        await _insert_event(connection, run_id, agent, end.event)
        await _notify(connection, RunChannel.events, run_id)
        return EndedRun(
            client_id=ended.client_id,
            registering=ended.status == RunStatus.registering,
        )


async def list_run_events(
    engine: AsyncEngine, run_id: str, after: int
) -> tuple[bool, list[RecordedEvent]]:
    """Whether the run hasn't ended, and its events recorded after the event id after
    but sources_cited, in order; read in that order, so an ended run's events are all
    there"""
    async with engine.connect() as connection:
        running = (
            await connection.scalar(select(runs.c.status).where(runs.c.id == run_id))
            in _ACTIVE
        )
        rows = (
            await connection.execute(
                select(run_events.c.id, cast(run_events.c.event, Text).label("data"))
                .where(
                    run_events.c.run_id == run_id,
                    run_events.c.id > after,
                    ~_SOURCES_CITED_EVENT,
                )
                .order_by(run_events.c.id)
            )
        ).all()
    return running, [RecordedEvent.model_validate(row._asdict()) for row in rows]


async def get_answer_text(
    engine: AsyncEngine, thread_id: UUID, agent: str, message_id: str
) -> str | None:
    """The text of the message message_id that agent sent in a run of the thread, as
    it was last sent, or None when agent sent no such text"""
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                select(run_events.c.type, run_events.c.event)
                .join(runs, runs.c.id == run_events.c.run_id)
                .where(
                    runs.c.thread_id == thread_id,
                    run_events.c.agent == agent,
                    run_events.c.type.in_(
                        (
                            EventType.TEXT_MESSAGE_START.value,
                            EventType.TEXT_MESSAGE_CONTENT.value,
                        )
                    ),
                    run_events.c.event["messageId"].astext == message_id,
                )
                .order_by(run_events.c.id)
            )
        ).all()
    text = ""
    for type_, event in rows:
        text = (
            "" if type_ == EventType.TEXT_MESSAGE_START.value else text + event["delta"]
        )
    return text or None


async def update_cancel_requested(engine: AsyncEngine, run_id: str) -> bool:
    """Marks the running run as asked to be cancelled and notifies its owner; whether
    it was still running"""
    async with engine.begin() as connection:
        requested = await connection.scalar(
            update(runs)
            .where(runs.c.id == run_id, runs.c.status == RunStatus.running)
            .values(cancel_requested_at=func.now())
            .returning(runs.c.id)
        )
        if requested is None:
            return False
        await _notify(connection, RunChannel.cancels, run_id)
        return True


async def update_heartbeats(
    engine: AsyncEngine, owner: str, run_ids: Collection[str]
) -> Heartbeat:
    """Marks owner's runs among run_ids alive, and says which of run_ids are running
    without owner and which of them someone asked to cancel"""
    running = runs.c.status == RunStatus.running
    async with engine.begin() as connection:
        await connection.execute(
            update(run_owners)
            .where(run_owners.c.run_id.in_(run_ids), run_owners.c.owner == owner)
            .values(heartbeat_at=func.now())
        )
        rows = (
            await connection.execute(
                select(
                    runs.c.id,
                    and_(running, run_owners.c.owner.is_distinct_from(owner)).label(
                        "lost"
                    ),
                    and_(running, runs.c.cancel_requested_at.is_not(None)).label(
                        "cancel_requested"
                    ),
                )
                .outerjoin(run_owners, run_owners.c.run_id == runs.c.id)
                .where(runs.c.id.in_(run_ids))
            )
        ).all()
    return Heartbeat(
        lost=frozenset(row.id for row in rows if row.lost),
        cancel_requested=frozenset(
            row.id for row in rows if row.cancel_requested and not row.lost
        ),
    )


def _claimed[Claimed: StaleRun | PendingRun](
    claimed: type[Claimed], row: Row
) -> Claimed | UnreadableRun:
    """The claimed run in row, or the run as unreadable when its stored turn isn't one"""
    try:
        return claimed.model_validate(row._asdict())
    except ValidationError as error:
        return UnreadableRun(
            id=row.id, kind=row.kind, started_at=row.started_at, error=str(error)
        )


async def claim_pending(
    engine: AsyncEngine,
    owner: str,
    kinds: Collection[ThreadKind],
    pending_timeout_s: float,
    limit: int,
) -> list[PendingRun | UnreadableRun]:
    """Makes owner the owner of up to limit of the oldest pending runs on threads of
    kinds that have waited less than pending_timeout_s, as running, locking each so
    only one of two racing processes gets it"""
    pending = (
        select(runs.c.id)
        .join(threads, threads.c.id == runs.c.thread_id)
        .where(
            threads.c.kind.in_(kinds),
            runs.c.status == RunStatus.pending,
            runs.c.created_at >= func.now() - timedelta(seconds=pending_timeout_s),
        )
        .order_by(runs.c.created_at, runs.c.id)
        .limit(limit)
        .with_for_update(of=runs, skip_locked=True)
    )
    async with engine.begin() as connection:
        rows = (
            await connection.execute(
                update(runs)
                .where(runs.c.thread_id == threads.c.id, runs.c.id.in_(pending))
                .values(status=RunStatus.running, started_at=func.now())
                .returning(
                    runs.c.id,
                    threads.c.kind,
                    threads.c.user_id,
                    runs.c.client_id,
                    runs.c.input,
                    runs.c.started_at,
                )
            )
        ).all()
        if rows:
            await connection.execute(
                insert(run_owners), [{"run_id": row.id, "owner": owner} for row in rows]
            )
        return [_claimed(PendingRun, row) for row in rows]


async def list_expired_runs(
    engine: AsyncEngine,
    kinds: Collection[ThreadKind],
    status: RunStatus,
    timeout_s: float,
) -> list[RunView]:
    """The runs on threads of kinds still in status timeout_s or longer after they
    were created"""
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                select(*_RUN_VIEW)
                .join(threads, threads.c.id == runs.c.thread_id)
                .where(
                    threads.c.kind.in_(kinds),
                    runs.c.status == status,
                    runs.c.created_at < func.now() - timedelta(seconds=timeout_s),
                )
            )
        ).all()
    return [RunView.model_validate(row._asdict()) for row in rows]


async def claim_stale(
    engine: AsyncEngine,
    owner: str,
    kinds: Collection[ThreadKind],
    dead_after_s: float,
    resume_within_s: float,
    deep_research_resume_within_s: float,
    limit: int,
) -> list[StaleRun | UnreadableRun]:
    """Makes owner the owner of up to limit running runs on threads of kinds with no
    owner or one that hasn't marked them alive for dead_after_s, locking each so only
    one of two racing processes gets it; one resumes when it started within
    resume_within_s, or deep_research_resume_within_s on a research thread"""
    started_at = func.coalesce(runs.c.started_at, runs.c.created_at)
    stale = (
        select(runs.c.id)
        .join(threads, threads.c.id == runs.c.thread_id)
        .outerjoin(run_owners, run_owners.c.run_id == runs.c.id)
        .where(
            threads.c.kind.in_(kinds),
            runs.c.status == RunStatus.running,
            or_(
                run_owners.c.heartbeat_at.is_(None),
                run_owners.c.heartbeat_at
                < func.now() - timedelta(seconds=dead_after_s),
            ),
        )
        .limit(limit)
        .with_for_update(of=runs, skip_locked=True)
    )
    async with engine.begin() as connection:
        rows = (
            await connection.execute(
                update(runs)
                .where(runs.c.thread_id == threads.c.id, runs.c.id.in_(stale))
                .values(attempts=runs.c.attempts + 1)
                .returning(
                    runs.c.id,
                    threads.c.kind,
                    threads.c.user_id,
                    runs.c.client_id,
                    runs.c.input,
                    started_at.label("started_at"),
                    (
                        started_at
                        >= func.now()
                        - case(
                            (
                                threads.c.kind == ThreadKind.research,
                                timedelta(seconds=deep_research_resume_within_s),
                            ),
                            else_=timedelta(seconds=resume_within_s),
                        )
                    ).label("resumable"),
                    runs.c.cancel_requested_at.is_not(None).label("cancel_requested"),
                    runs.c.attempts,
                )
            )
        ).all()
        if rows:
            await connection.execute(
                upsert(run_owners)
                .values([{"run_id": row.id, "owner": owner} for row in rows])
                .on_conflict_do_update(
                    index_elements=[run_owners.c.run_id],
                    set_={"owner": owner, "heartbeat_at": func.now()},
                )
            )
        return [_claimed(StaleRun, row) for row in rows]


async def release(engine: AsyncEngine, owner: str) -> None:
    """Gives up owner's runs, so the next sweep of any process takes them over"""
    async with engine.begin() as connection:
        await connection.execute(delete(run_owners).where(run_owners.c.owner == owner))


async def get_run(
    engine: AsyncEngine, kinds: Collection[ThreadKind], user_id: UUID, run_id: str
) -> RunView | None:
    """The run, when it is on one of the user's threads of kinds"""
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(*_RUN_VIEW)
                .join(threads, threads.c.id == runs.c.thread_id)
                .where(
                    runs.c.id == run_id,
                    threads.c.kind.in_(kinds),
                    threads.c.user_id == user_id,
                )
            )
        ).first()
    return None if row is None else RunView.model_validate(row._asdict())


async def list_thread_messages(
    engine: AsyncEngine, thread_id: UUID, before: datetime | None, limit: int
) -> list[ThreadMessage]:
    """The latest limit messages of the thread, written before before when given,
    oldest first"""
    query = (
        select(
            messages.c.id,
            messages.c.run_id,
            messages.c.role,
            messages.c.content,
            messages.c.created_at,
        )
        .where(messages.c.thread_id == thread_id)
        .order_by(messages.c.created_at.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(messages.c.created_at < before)
    async with engine.connect() as connection:
        rows = (await connection.execute(query)).all()
    return [ThreadMessage.model_validate(row._asdict()) for row in reversed(rows)]
