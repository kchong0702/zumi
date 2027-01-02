import asyncio
import json
import math
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import aclosing
from uuid import UUID, uuid5

import structlog
from ag_ui.core import (
    CustomEvent,
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunStartedEvent,
    UserMessage,
)
from agent_runtime import (
    AgentRuntime,
    CancelReason,
    CreatedRunRead,
    MultitaskStrategy,
    RunEndRead,
    RunNotFound,
    RunStatus,
    RunStatusRead,
    ThreadNotFound,
    ThreadStatus,
)
from agent_runtime import RunRead as RuntimeRunRead
from opentelemetry import context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from psycopg import AsyncConnection, sql
from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.enums import Mode
from src.app.actor import set_actor, user_actor
from src.app.agui.run_registry import RunRegistry
from src.clients.mcp import read_tool
from src.core.config import DatabaseSettings, McpSettings, RunSettings
from src.db.engine import psycopg_url
from src.features.runs.constants import (
    REFUSED_DECISION_CODES,
    RUN_QUEUED,
    SCHEDULE,
    WAKE_CLIENT,
)
from src.features.runs.enums import Delivery, RunSignal
from src.features.runs.repository import (
    create_or_update_run,
    list_runs,
    update_run_end,
)
from src.features.runs.schemas import (
    RunEventRead,
    RunInputWrite,
    RunRead,
    UserSettings,
    user_text,
)
from src.features.threads.repository import get_thread_by_id
from src.shared.outbox.schemas import OutboxMessageRead, ThreadWakePayload
from src.shared.outbox.worker import OutboxWorker

_STOPPED = {
    "attempts_exhausted": "The assistant kept stopping on this message.",
    "drains_exhausted": "The assistant kept stopping on this message.",
    "timeout": "The assistant took too long on this message.",
}
"""What a run the runtime ended as an error says, by the runtime's error code"""


def _refused(run: RuntimeRunRead) -> bool:
    """Whether the run answered with a decision that was refused, which changed
    nothing"""
    if run.status != RunStatus.interrupted or run.result is None:
        return False
    return json.loads(run.result).get("code") in REFUSED_DECISION_CODES


def _end(run: RuntimeRunRead) -> str:
    """The run's terminal AG-UI event as JSON: the one its handler returned, else one
    made from how it ended"""
    if run.result is not None:
        return run.result.decode()
    stamp = {
        "timestamp": round((run.ended_at or run.created_at).timestamp() * 1000),
        "metadata": {"agent": run.graph_id},
    }
    if run.status == RunStatus.error:
        return RunErrorEvent(
            message=_STOPPED.get(run.error_code or "")
            or run.error
            or "The assistant stopped on this message.",
            code=run.error_code,
            **stamp,
        ).model_dump_json(by_alias=True)
    return RunFinishedEvent(
        thread_id=str(run.thread_id),
        run_id=str(run.run_id),
        result={"steeredInto": str(run.taken_by)}
        if run.cancel_reason == CancelReason.taken
        else None,
        outcome=RunFinishedCancelledOutcome()
        if run.status == RunStatus.cancelled and run.cancel_reason != CancelReason.taken
        else None,
        **stamp,
    ).model_dump_json(by_alias=True)


class Runner:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        runtime: AgentRuntime,
        registry: RunRegistry | None,
        relay: OutboxWorker,
        database: DatabaseSettings,
        settings: RunSettings,
        mcp: McpSettings,
        on_end: Callable[[AsyncSession, UUID], Awaitable[None]],
    ) -> None:
        """Keeps the agents' runs in the agent runtime and what the harness keeps of
        them in its tables, and wakes the threads whose task runs ended"""
        self.runtime = runtime
        """The agent runtime, which queues, leases and streams the runs"""

        self._sessions = sessions
        """Sessions on the harness's tables"""

        self._registry = registry
        """Where users' runs are registered and ended, none without an MCP server"""

        self._database = database
        """Where to listen for wakes"""

        self._settings = settings
        """How often to probe the listening connection and how long to back off"""

        self._mcp = mcp
        """The MCP server, whose Hindsight keeps what users say"""

        self._on_end = on_end
        """What else a run's end does, given its transaction's session and the run"""

        self._relay = relay
        """Sends the outbox's messages to other services, told when a run's end or a
        wake added one"""

    async def save_run(self, run: RunInputWrite) -> None:
        """Keeps the run and its user's message as its input has them"""
        await create_or_update_run(self._sessions, run)

    async def start_run(
        self,
        graph_id: str,
        run: RunInputWrite,
        *,
        multitask_strategy: MultitaskStrategy = MultitaskStrategy.enqueue,
        yields: bool = False,
        interrupted_by: UUID | None = None,
    ) -> CreatedRunRead:
        """Creates the run of the graph in the runtime, or finds it, then keeps a new
        one here"""
        created = await self.runtime.runs.create(
            UUID(run.turn.thread_id),
            graph_id,
            run_id=UUID(run.turn.run_id),
            input=run.model_dump_json().encode(),
            multitask_strategy=multitask_strategy,
            yields=yields,
            interrupted_by=interrupted_by,
        )
        if created.created:
            await self.save_run(run)
        return created

    async def get_run(self, user_id: UUID, run_id: UUID) -> RunRead | None:
        """The run, when it is on one of the user's threads"""
        try:
            run = await self.runtime.runs.get(run_id)
        except RunNotFound:
            return None
        return next(iter(await list_runs(self._sessions, [run], user_id)), None)

    async def user_settings(self, run_id: UUID) -> UserSettings:
        """The user's settings the run was started with"""
        return UserSettings.model_validate(
            RunInputWrite.model_validate_json(
                await self.runtime.runs.get_input(run_id)
            ).turn.forwarded_props
            or {}
        )

    async def latest_runs(self, thread_ids: Sequence[UUID]) -> dict[UUID, RunRead]:
        """Each thread's newest run that started or waits to start, but one whose
        decision was refused, by thread"""
        latest: dict[UUID, RuntimeRunRead] = {}
        page_token: str | None = None
        while thread_ids and len(latest) < len(set(thread_ids)):
            page = await self.runtime.runs.list(
                thread_ids=thread_ids, page_token=page_token
            )
            for run in page.runs:
                if (
                    run.thread_id not in latest
                    and (run.started_at is not None or run.status == RunStatus.pending)
                    and not _refused(run)
                ):
                    latest[run.thread_id] = run
            page_token = page.next_page_token
            if page_token is None:
                break
        return {
            run.thread_id: run
            for run in await list_runs(self._sessions, list(latest.values()))
        }

    async def list_answers(
        self, thread_id: UUID, since: UUID
    ) -> dict[str, dict[str, JsonValue]]:
        """The user's decisions in the resume of the thread's runs created since the run
        since was, but refused ones, by the interrupt each answers"""
        created_at = (await self.runtime.runs.get(since)).created_at
        answers: dict[str, dict[str, JsonValue]] = {}
        page_token: str | None = None
        while True:
            page = await self.runtime.runs.list(
                thread_ids=[thread_id], page_token=page_token
            )
            for run in page.runs:
                if run.created_at < created_at:
                    return answers
                if _refused(run):
                    continue
                written = RunInputWrite.model_validate_json(
                    await self.runtime.runs.get_input(run.run_id)
                )
                for entry in written.turn.resume or []:
                    answers[entry.interrupt_id] = entry.payload
            page_token = page.next_page_token
            if page_token is None:
                return answers

    async def run_events(
        self, run_id: UUID, last_event_id: int
    ) -> AsyncIterator[RunEventRead]:
        """The run's AG-UI events after last_event_id: RUN_STARTED and run_queued at
        first, then each event as it is sent with its id, then its terminal event"""
        announced = last_event_id != 0
        async with aclosing(
            self.runtime.runs.join_stream(run_id, last_event_id=last_event_id)
        ) as frames:
            async for frame in frames:
                if isinstance(frame, RunStatusRead):
                    if announced:
                        continue
                    announced = True
                    run = await self.runtime.runs.get(run_id)
                    stamp = {
                        "timestamp": round(run.created_at.timestamp() * 1000),
                        "metadata": {"agent": run.graph_id},
                    }
                    yield RunEventRead(
                        data=RunStartedEvent(
                            thread_id=str(run.thread_id),
                            run_id=str(run_id),
                            **stamp,
                        ).model_dump_json(by_alias=True),
                    )
                    if frame.status == RunStatus.queued:
                        yield RunEventRead(
                            data=CustomEvent(
                                name=RUN_QUEUED,
                                value={
                                    "delivery": Delivery.steer
                                    if run.multitask_strategy == MultitaskStrategy.steer
                                    else Delivery.queue
                                },
                                **stamp,
                            ).model_dump_json(by_alias=True),
                        )
                elif isinstance(frame, RunEndRead):
                    yield RunEventRead(data=_end(frame.run))
                else:
                    yield RunEventRead(id=frame.id, data=frame.payload.decode())

    async def answer_text(
        self, thread_id: UUID, run_id: UUID, agent: str, message_id: str
    ) -> str | None:
        """The text of the message message_id that agent sent in the ended run of the
        thread, as last sent; none when there is no such text or its events are gone"""
        try:
            run = await self.runtime.runs.get(run_id)
        except RunNotFound:
            return None
        if run.thread_id != thread_id or run.ended_at is None:
            return None
        text = ""
        async with aclosing(self.runtime.runs.join_stream(run_id)) as frames:
            async for frame in frames:
                if isinstance(frame, RunEndRead) and frame.events_pruned:
                    return None
                if isinstance(frame, RunEndRead | RunStatusRead):
                    continue
                event = json.loads(frame.payload)
                if (
                    event.get("messageId") != message_id
                    or event.get("metadata", {}).get("agent") != agent
                ):
                    continue
                if frame.type == EventType.TEXT_MESSAGE_START:
                    text = ""
                elif frame.type == EventType.TEXT_MESSAGE_CONTENT:
                    text += event["delta"]
        return text or None

    async def handle_end(self, run: RuntimeRunRead) -> None:
        """Records the run's end once, wakes its thread's parent, checks its sources, has
        Hindsight keep the user's message and ends the run at the registry"""
        written = RunInputWrite.model_validate_json(
            await self.runtime.runs.get_input(run.run_id)
        )
        set_actor(user_actor(written.user_id))
        await self.save_run(written)
        async with self._sessions.begin() as session:
            ended = await update_run_end(
                session,
                run,
                wakes=run.started_at is not None
                and run.cancel_reason != CancelReason.taken
                and not _refused(run),
                deleted=written.deleted and run.started_at is None,
            )
            if ended:
                await self._on_end(session, run.run_id)
        self._relay.notify()
        if written.registered and self._registry is not None:
            text = (
                "" if written.user_content is None else user_text(written.user_content)
            )
            if (
                ended
                and run.started_at is not None
                and text
                and (written.turn.forwarded_props or {}).get("source") != SCHEDULE
            ):
                message_id = next(
                    message.id
                    for message in reversed(written.turn.messages)
                    if isinstance(message, UserMessage)
                )
                log = structlog.stdlib.get_logger().bind(message_id=message_id)
                try:
                    kept = await read_tool(
                        self._mcp,
                        self._registry.run_tokens(run.run_id, written.user_id, True),
                        "hindsight_retain",
                        {"content": text, "document_id": message_id},
                    )
                except Exception:
                    log.warning("retaining the user's message failed", exc_info=True)
                else:
                    if kept.is_error:
                        log.warning("Hindsight refused the user's message")
            await self._registry.end_run(run.run_id)

    async def wake(self, message: OutboxMessageRead) -> bool:
        """Starts a run on the wake's thread, behind its other runs, naming the task that
        woke it, unless the thread is gone or waits for the user"""
        wake = ThreadWakePayload.model_validate_json(message.message)
        thread = await get_thread_by_id(self._sessions, wake.thread_id)
        if thread is None:
            structlog.stdlib.get_logger().warning(
                "dropping the wake of a gone thread", thread_id=str(wake.thread_id)
            )
            return True
        try:
            paused = await self.runtime.threads.get(thread.id)
        except ThreadNotFound:
            return True
        if paused.status == ThreadStatus.interrupted:
            return True
        woken = await self.runtime.runs.get(UUID(wake.run_id))
        run_id = uuid5(woken.run_id, "wake")
        latest = (
            await self.runtime.runs.list(thread_ids=[thread.id], page_size=1)
        ).runs[0]
        token = context.attach(
            TraceContextTextMapPropagator().extract(
                {} if woken.traceparent is None else {"traceparent": woken.traceparent}
            )
        )
        try:
            await self.start_run(
                latest.graph_id,
                RunInputWrite(
                    turn=RunAgentInput(
                        thread_id=str(thread.id),
                        run_id=str(run_id),
                        state={},
                        messages=[],
                        tools=[],
                        context=[],
                        forwarded_props={
                            "mode": Mode.normal,
                            "woken_task": str(woken.thread_id),
                            **(await self.user_settings(latest.run_id)).model_dump(
                                mode="json"
                            ),
                        },
                    ),
                    user_id=thread.user_id,
                    client_id=WAKE_CLIENT,
                    user_content=None,
                    registered=False,
                ),
                yields=True,
            )
        finally:
            context.detach(token)
        self._relay.notify()
        return True

    async def _notified(self) -> AsyncIterator[None]:
        """Each wake a run's end sends, on a connection of its own probed every
        heartbeat_s; raises when it fails"""
        probe_s = math.ceil(self._settings.heartbeat_s)
        async with await AsyncConnection.connect(
            psycopg_url(self._database),
            autocommit=True,
            options=f"-c search_path={self._database.schema_name}",
            keepalives=1,
            keepalives_idle=probe_s,
            keepalives_interval=probe_s,
            keepalives_count=3,
        ) as connection:
            schema = await (
                await connection.execute("SELECT current_schema()")
            ).fetchone()
            await connection.execute(
                sql.SQL("LISTEN {}").format(
                    sql.Identifier(f"{schema[0]}.{RunSignal.wake}")
                )
            )
            async for _ in connection.notifies():
                yield

    async def follow_wakes(self, notify: Callable[[], None]) -> None:
        """Calls notify on each wake a run's end sends, listening again with backoff up
        to poll_s after the connection fails"""
        backoff_s = 1.0
        while True:
            try:
                async for _ in self._notified():
                    backoff_s = 1.0
                    notify()
            except Exception:
                structlog.stdlib.get_logger().exception("listening for wakes failed")
            await asyncio.sleep(backoff_s)
            backoff_s = min(backoff_s * 2, self._settings.poll_s)
