import asyncio
import contextvars
import socket
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Sequence
from contextlib import aclosing, asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import structlog
from ag_ui.core import CustomEvent, RunAgentInput, RunErrorEvent, RunFinishedEvent
from fastapi.sse import ServerSentEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from src.agents.enums import Mode
from src.app.agui.events import (
    MESSAGE_UNREADABLE,
    cancelled,
    end_run,
    record_run,
    run_queued,
    run_started,
    stale_end,
)
from src.app.agui.run_registry import RunRegistry
from src.app.agui.served_agent import ServedAgent
from src.core.config import (
    DeepResearchSettings,
    RunSettings,
    SpendSettings,
)
from src.features.approvals.repository import list_waiting_approvals
from src.features.runs.enums import Delivery, RunErrorCode, RunSignal, RunStatus
from src.features.runs.errors import RunExists, ThreadBusy
from src.features.runs.repository import (
    create_run,
    delete_queued_message,
    get_run,
    get_run_traceparent,
    lease_pending,
    lease_stale,
    list_expired_runs,
    list_queued_runs,
    release,
    update_cancel_requested,
    update_expired_threads,
    update_heartbeats,
    update_run_registered,
    update_run_sent_now,
)
from src.features.threads.repository import get_thread_by_id
from src.infrastructure import get_traceparent
from src.infrastructure.event_streams.run_event_stream import RunEventStream
from src.infrastructure.message_queues import MessageQueue
from src.shared.outbox.constants import QUEUE_SUBJECTS
from src.shared.outbox.enums import Subject
from src.shared.outbox.schemas import (
    OutboxMessageRead,
    RunStartedPayload,
    ThreadWakePayload,
)
from src.shared.outbox.worker import OutboxWorker

HARNESS_CLIENT = "harness"
"""The client of a run the harness starts for a task"""

WAKE_CLIENT = "harness-wake"
"""The client of a run the harness starts on a thread to tell it a task's news, which
a user's new run on the thread cancels"""

TOOLS_UNAVAILABLE = (
    "Zumi can't reach its tools right now, so it couldn't answer this message. "
    "Please try again."
)
"""What a run the registry didn't register ends with"""


def _registered(client_id: str) -> bool:
    """Whether a run from client_id that reached pending is registered: a user's run
    is, one the harness started is not"""
    return client_id not in (HARNESS_CLIENT, WAKE_CLIENT)


async def _logged(step: Callable[[], Awaitable[object]]) -> None:
    """Runs step, logging it when it fails"""
    try:
        await step()
    except Exception:
        structlog.stdlib.get_logger().exception("run upkeep failed")


async def _every(seconds: float, step: Callable[[], Awaitable[object]]) -> None:
    """Runs step every seconds, logging any step that fails and carrying on"""
    while True:
        await asyncio.sleep(seconds)
        await _logged(step)


class Runner:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        event_stream: RunEventStream,
        message_queue: MessageQueue,
        settings: RunSettings,
        spend: SpendSettings,
        deep_research: DeepResearchSettings,
        registering_timeout_s: float,
        relay_s: float,
        approval_expires_after: timedelta,
        agents: Sequence[ServedAgent],
        registry: RunRegistry | None,
        on_end: Callable[[AsyncSession, UUID], Awaitable[None]],
    ) -> None:
        """Works on agents' runs in this process, apart from the requests that start
        or read them, and takes over the runs of processes that stopped"""
        self.owner = f"{socket.gethostname()}:{uuid4().hex[:8]}"
        """This process's name as a run's owner: its host and a suffix new each start"""

        self._sessions = sessions
        """Sessions on the harness's tables"""

        self._event_stream = event_stream
        """Where runs' events and the signals between processes go"""

        self._message_queue = message_queue
        """What takes the outbox's messages to other services"""

        self._settings = settings
        """How often to mark runs alive and sweep, and when to give up on a run"""

        self._spend = spend
        """What each model and paid provider costs"""

        self._deep_research = deep_research
        """When to give up on a deep research run"""

        self._registering_timeout_s = registering_timeout_s
        """How long registering a run may take before the sweep gives up on it"""

        self._on_end = on_end
        """What else a run's end does, given its transaction's session and the run"""

        self._approval_expires_after = approval_expires_after
        """How long an action waits for the user before it is given up"""

        self._agents = {served.name: served for served in agents}
        """The agents this process serves, by name"""

        self._kinds = {
            kind: served for served in agents for kind in served.thread_kinds
        }
        """The agent each kind of thread this process serves runs on, by kind"""

        self._registry = registry
        """Where runs are registered and ended, none when no run acts for its user"""

        self._workers: dict[UUID, asyncio.Task[None]] = {}
        """The task recording each run this process works on, until the run ends"""

        self._tasks: set[asyncio.Task[None]] = set()
        """Every worker task until it stops, closing what its run held included, and
        every step in the background, such as ending a run at the registry"""

        self._wake_slots = asyncio.Semaphore(settings.max_workers)
        """One slot for each wake that may start or run at once"""

        self._wakes = OutboxWorker(
            sessions,
            (Subject.threads_wake,),
            self._wake_thread,
            heartbeat_s=settings.heartbeat_s,
            dead_after_s=settings.dead_after_s,
            look_s=settings.poll_s,
            retry_s=settings.wake_retry_s,
            max_attempts=settings.max_wake_attempts,
            slots=self._wake_slots,
        )
        """Wakes the threads whose task runs ended"""

        self._relay = OutboxWorker(
            sessions,
            QUEUE_SUBJECTS,
            message_queue.send,
            heartbeat_s=settings.heartbeat_s,
            dead_after_s=settings.dead_after_s,
            look_s=relay_s,
            retry_s=relay_s,
        )
        """Sends the messages to other services through the message queue"""

        self._cancels: set[UUID] = set()
        """The runs whose workers this process cancelled because someone asked"""

        self._leasing = asyncio.Lock()
        """Held while this process takes runs on, so it never takes more than it has
        free workers for"""

        self._stopping = False
        """Whether this process stopped taking runs"""

    def _spawn(self, work: Coroutine[None, None, None]) -> None:
        """Runs work in a task this process waits for before it stops"""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _forget(self, turn: RunAgentInput, task: asyncio.Task[None]) -> None:
        """Drops the run's worker once it stopped, starts a pending run on the free
        worker, relays what its end added to the outbox and logs what the worker failed
        with"""
        run_id = UUID(turn.run_id)
        if self._workers.get(run_id) is task:
            del self._workers[run_id]
        self._tasks.discard(task)
        self._cancels.discard(run_id)
        if not self._stopping:
            self._spawn(_logged(self.lease))
        self._relay.notify()
        if task.cancelled():
            return
        if error := task.exception():
            structlog.stdlib.get_logger().error(
                "run worker failed", run_id=turn.run_id, exc_info=error
            )

    def _work(
        self,
        served: ServedAgent,
        turn: RunAgentInput,
        user_id: UUID,
        started_at: datetime,
        resumed: bool,
        client_id: str,
        traceparent: str | None,
    ) -> None:
        """Starts the task that records user_id's turn, sent by client_id, in
        traceparent's trace, in a context of its own so MLflow traces it apart"""
        run_id = UUID(turn.run_id)
        task = asyncio.create_task(
            record_run(
                self._sessions,
                self._event_stream,
                self.owner,
                served,
                turn,
                user_id,
                started_at,
                resumed,
                _registered(client_id),
                self._registry,
                self._cancels,
                lambda: self._workers.pop(run_id, None),
                self._spawn,
                self._on_end,
                traceparent,
                self._spend,
            ),
            context=contextvars.Context(),
        )
        self._workers[run_id] = task
        self._tasks.add(task)
        task.add_done_callback(lambda done: self._forget(turn, done))

    async def _end_run(
        self,
        owner: str | None,
        served: ServedAgent,
        run_id: UUID,
        started_at: datetime,
        event: RunFinishedEvent | RunErrorEvent,
    ) -> bool:
        """Ends a run no worker works on with event, while owner holds it or, with no
        owner, while it is registering, pending or queued, relays what its end added to
        the outbox, then ends it at the registry when it registered the run; says
        whether it ended"""
        ended = await end_run(
            self._sessions,
            self._event_stream,
            owner,
            served,
            run_id,
            started_at,
            event,
            self._on_end,
        )
        if ended is not None:
            self._relay.notify()
        if (
            ended is not None
            and ended.status != RunStatus.registering
            and _registered(ended.client_id)
            and self._registry is not None
        ):
            self._spawn(self._registry.end_run(run_id))
        return ended is not None

    async def lease(self) -> set[UUID]:
        """Starts this process's free workers on the oldest pending runs of its agents
        and returns their ids"""
        started: set[UUID] = set()
        async with self._leasing:
            free = self._settings.max_workers - len(self._workers)
            if self._stopping or free <= 0:
                return started
            for run in await lease_pending(
                self._sessions,
                self.owner,
                list(self._kinds),
                self._settings.pending_timeout_s,
                free,
            ):
                served = self._kinds[run.kind]
                started_at = run.started_at or datetime.now(UTC)
                if run.input is None:
                    await self._end_run(
                        self.owner,
                        served,
                        run.id,
                        started_at,
                        RunErrorEvent(
                            message=MESSAGE_UNREADABLE, code=RunErrorCode.storage_error
                        ),
                    )
                    continue
                self._work(
                    served,
                    run.input,
                    run.user_id,
                    started_at,
                    resumed=False,
                    client_id=run.client_id,
                    traceparent=run.traceparent,
                )
                started.add(run.id)
        return started

    async def cancel(self, agent: str, thread_id: str, run_id: UUID) -> bool:
        """Ends the agent's run on the thread as cancelled while it is registering, queued
        or waits to start, or asks the process working on it to cancel it; says whether
        it had not ended"""
        if await self._end_run(
            None,
            self._agents[agent],
            run_id,
            datetime.now(UTC),
            cancelled(thread_id, run_id),
        ):
            return True
        return await update_cancel_requested(self._sessions, self._event_stream, run_id)

    async def cancel_and_wait(
        self, agent: str, thread_id: str, run_id: UUID, wait_s: float
    ) -> bool:
        """Cancels the agent's run on the thread and says whether it ended within
        wait_s"""
        await self.cancel(agent, thread_id, run_id)
        try:
            async with asyncio.timeout(wait_s):
                async with aclosing(self.events(run_id, sys.maxsize)) as events:
                    async for _ in events:
                        pass
        except TimeoutError:
            return False
        return True

    async def cancel_task(
        self, agent: str, thread_id: str, run_id: UUID, wait_s: float
    ) -> bool:
        """Cancels the agent's queued runs on the thread, then its run as cancel_and_wait
        does"""
        for queued in await list_queued_runs(self._sessions, UUID(thread_id)):
            await self.cancel(agent, thread_id, queued)
        return await self.cancel_and_wait(agent, thread_id, run_id, wait_s)

    async def start(
        self,
        served: ServedAgent,
        thread: UUID,
        user_id: UUID,
        client_id: str,
        turn: RunAgentInput,
        user_text: str | None,
        access_token: str | None,
        delivery: Delivery = Delivery.queue,
        traceparent: str | None = None,
    ) -> None:
        """Records user_id's new run from client_id with its RUN_STARTED, as registering
        when the registry is set and the caller's access_token is given, none for a run
        the harness starts, else as pending; a wake run adds that it started to the
        outbox and relays it, and a user's run first cancels each wake run it finds on
        the thread within wake_cancel_s. A user's message the thread is busy with
        another run for, unless it answers an action, is registered at once and queued for
        delivery behind it. Then
        registers a registering run at the registry as the caller, ending a run that
        fails it as tools_unavailable, and starts a pending run here when a worker is
        free, else tells every process it waits"""
        run_id = UUID(turn.run_id)
        registering = access_token is not None and self._registry is not None
        queued: CustomEvent | None = None
        registered_early = False
        unregistered = False
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._settings.wake_cancel_s
        try:
            while True:
                try:
                    status = await create_run(
                        self._sessions,
                        self._event_stream,
                        thread,
                        client_id,
                        turn,
                        user_text,
                        RunStatus.registering
                        if registering and (queued is None or unregistered)
                        else RunStatus.pending,
                        served.name,
                        run_started(served.name, turn),
                        RunStartedPayload(run_id=turn.run_id, user_id=user_id)
                        if client_id == WAKE_CLIENT
                        else None,
                        queued,
                        delivery,
                        traceparent or get_traceparent(),
                        self._approval_expires_after if served.asks_approval else None,
                    )
                    break
                except ThreadBusy as busy:
                    if (
                        client_id in (HARNESS_CLIENT, WAKE_CLIENT)
                        or user_text is None
                        or turn.resume
                        or loop.time() >= deadline
                    ):
                        raise
                    if queued is not None:
                        continue
                    if (
                        busy.running_run_id is not None
                        and busy.client_id == WAKE_CLIENT
                        and await self.cancel_and_wait(
                            served.name,
                            turn.thread_id,
                            busy.running_run_id,
                            deadline - loop.time(),
                        )
                    ):
                        continue
                    if registering:
                        registered_early = await self._registry.register_run(
                            run_id, access_token
                        )
                        unregistered = not registered_early
                    queued = run_queued(served.name, delivery)
        except BaseException as error:
            if registered_early and not isinstance(error, RunExists):
                self._spawn(self._registry.end_run(run_id))
            raise
        if client_id == WAKE_CLIENT:
            self._relay.notify()
        if unregistered:
            await end_run(
                self._sessions,
                self._event_stream,
                None,
                served,
                run_id,
                datetime.now(UTC),
                RunErrorEvent(
                    message=TOOLS_UNAVAILABLE, code=RunErrorCode.tools_unavailable
                ),
                self._on_end,
            )
            return
        if status == RunStatus.queued:
            return
        if status == RunStatus.registering:
            if not await self._registry.register_run(run_id, access_token):
                await self._end_run(
                    None,
                    served,
                    run_id,
                    datetime.now(UTC),
                    RunErrorEvent(
                        message=TOOLS_UNAVAILABLE, code=RunErrorCode.tools_unavailable
                    ),
                )
                return
            if not await update_run_registered(self._sessions, run_id):
                self._spawn(self._registry.end_run(run_id))
                return
        if run_id not in await self.lease():
            async with self._sessions.begin() as session:
                await self._event_stream.signal(session, RunSignal.pending, run_id)

    async def send_now(self, agent: str, thread_id: str, run_id: UUID) -> None:
        """Puts the queued run first in its thread's queue and cancels the thread's
        active run; raises RunNotQueued once it isn't queued"""
        active = await update_run_sent_now(self._sessions, self._event_stream, run_id)
        if active is not None:
            await self.cancel(agent, thread_id, active)

    async def delete_queued(self, agent: str, run_id: UUID) -> None:
        """Deletes the agent's queued run's message and ends the run as cancelled here
        and at the registry; raises RunNotQueued once it isn't queued"""
        await delete_queued_message(self._sessions, self._event_stream, run_id, agent)
        if self._registry is not None:
            self._spawn(self._registry.end_run(run_id))

    async def start_task(
        self,
        agent: str,
        thread: UUID,
        user_id: UUID,
        turn: RunAgentInput,
        user_text: str | None,
    ) -> None:
        """Queues user_id's run of the agent on the thread as the harness, with the
        user's text for the transcript"""
        await self.start(
            self._agents[agent],
            thread,
            user_id,
            HARNESS_CLIENT,
            turn,
            user_text,
            None,
        )

    async def _until_ended(self, run_id: UUID) -> None:
        """Waits until the run ended"""
        async with aclosing(self.events(run_id, sys.maxsize)) as events:
            async for _ in events:
                pass

    async def _wake_thread(self, message: OutboxMessageRead) -> bool:
        """Starts a run on the wake's thread once no run holds it, taking a slot only to
        start and follow it, and says whether that run ended well; the thread's next run
        tells what a wake on a thread that waits for the user would"""
        wake = ThreadWakePayload.model_validate_json(message.message)
        log = structlog.stdlib.get_logger()
        held = False
        try:
            thread = await get_thread_by_id(self._sessions, wake.thread_id)
            if thread is None:
                log.warning(
                    "dropping the wake of a gone thread", thread_id=str(wake.thread_id)
                )
                return True
            run_id = uuid7()
            turn = RunAgentInput(
                thread_id=str(thread.id),
                run_id=str(run_id),
                state={},
                messages=[],
                tools=[],
                context=[],
                forwarded_props={"mode": Mode.normal},
            )
            traceparent = await get_run_traceparent(self._sessions, UUID(wake.run_id))
            while True:
                async with self._sessions() as session:
                    if await list_waiting_approvals(
                        session, thread.id, self._approval_expires_after
                    ):
                        return True
                await self._wake_slots.acquire()
                held = True
                try:
                    await self.start(
                        self._kinds[thread.kind],
                        thread.id,
                        thread.user_id,
                        WAKE_CLIENT,
                        turn,
                        None,
                        None,
                        traceparent=traceparent,
                    )
                    break
                except ThreadBusy as busy:
                    self._wake_slots.release()
                    held = False
                    if busy.running_run_id is not None:
                        log.info(
                            "the thread is busy, so its wake waits for its run",
                            thread_id=str(wake.thread_id),
                            run_id=str(busy.running_run_id),
                        )
                        await self._until_ended(busy.running_run_id)
            await self._until_ended(run_id)
            run = await get_run(self._sessions, thread.user_id, run_id)
            return run is not None and run.status in (
                RunStatus.finished,
                RunStatus.interrupted,
            )
        finally:
            if held:
                self._wake_slots.release()

    async def _relay_messages(self) -> None:
        """Connects the message queue, then sends it the messages to other services"""
        try:
            await self._message_queue.connect(self.owner)
            if self._message_queue.connected:
                await self._relay.run()
        finally:
            await self._message_queue.close()

    def _cancel(self, run_id: UUID) -> None:
        """Cancels this process's worker on the run, which ends it as cancelled"""
        if run_id in self._workers and run_id not in self._cancels:
            self._cancels.add(run_id)
            self._workers[run_id].cancel()

    async def _beat(self) -> None:
        """Marks this process's runs alive, stops the workers of the runs another
        process took and cancels the runs someone asked to cancel"""
        if not self._workers:
            return
        beat = await update_heartbeats(self._sessions, self.owner, list(self._workers))
        for run_id in beat.lost & self._workers.keys():
            structlog.stdlib.get_logger().warning(
                "run lost to another process", run_id=str(run_id)
            )
            self._workers[run_id].cancel()
        for run_id in beat.cancel_requested:
            self._cancel(run_id)

    async def _take_over(self) -> None:
        """Takes over the runs no process marked alive lately, as many as this process
        has free workers for: resumes them, or ends those that can't resume"""
        async with self._leasing:
            free = self._settings.max_workers - len(self._workers)
            if self._stopping or free <= 0:
                return
            for run in await lease_stale(
                self._sessions,
                self.owner,
                list(self._kinds),
                self._settings.dead_after_s,
                self._settings.resume_within_s,
                self._deep_research.resume_within_s,
                free,
            ):
                if run.id in self._workers:
                    continue
                served = self._kinds[run.kind]
                started_at = run.started_at or datetime.now(UTC)
                structlog.stdlib.get_logger().warning(
                    "run taken over", agent=served.name, run_id=str(run.id)
                )
                ending = stale_end(run, self._settings.max_attempts)
                if ending is not None:
                    await self._end_run(self.owner, served, run.id, started_at, ending)
                elif run.input is not None:
                    self._work(
                        served,
                        run.input,
                        run.user_id,
                        started_at,
                        resumed=True,
                        client_id=run.client_id,
                        traceparent=run.traceparent,
                    )

    async def sweep(self) -> None:
        """Ends the runs whose registering outlasted every try and its margin, and those
        that waited pending_timeout_s for a worker, gives up on the actions nobody
        answered in time, takes over the runs no process
        marked alive lately, then starts pending runs on the workers left"""
        for served in self._agents.values():
            for abandoned in await list_expired_runs(
                self._sessions,
                served.thread_kinds,
                RunStatus.registering,
                self._registering_timeout_s,
            ):
                await self._end_run(
                    None,
                    served,
                    abandoned.id,
                    abandoned.created_at,
                    RunErrorEvent(
                        message=TOOLS_UNAVAILABLE, code=RunErrorCode.tools_unavailable
                    ),
                )
            for expired in await list_expired_runs(
                self._sessions,
                served.thread_kinds,
                RunStatus.pending,
                self._settings.pending_timeout_s,
            ):
                await self._end_run(
                    None,
                    served,
                    expired.id,
                    expired.created_at,
                    RunErrorEvent(
                        message="The assistant was too busy to start this message.",
                        code=RunErrorCode.timeout,
                    ),
                )
        await update_expired_threads(
            self._sessions, self._event_stream, self._approval_expires_after
        )
        await self._take_over()
        await self.lease()

    async def _follow_signals(self) -> None:
        """Cancels each run someone asked to cancel, starts pending runs when one waits
        for a free worker, and takes wakes when a task run ended"""
        async with aclosing(self._event_stream.listen()) as signals:
            async for signal, run_id in signals:
                if signal == RunSignal.cancel:
                    self._cancel(run_id)
                elif signal == RunSignal.wake:
                    self._wakes.notify()
                else:
                    self._spawn(_logged(self.lease))

    async def stop(self) -> None:
        """Stops taking runs on and stops this process's workers, leaving their runs
        running for another process to take over, and waits for ended runs to close
        what they held"""
        self._stopping = True
        async with self._leasing:
            for task in self._workers.values():
                task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    @asynccontextmanager
    async def kept(self) -> AsyncIterator[None]:
        """Keeps this process's runs, the wakes and the outbox relay going until closed,
        then hands its runs over"""
        await _logged(self.sweep)
        upkeep = [
            asyncio.create_task(self._follow_signals()),
            asyncio.create_task(_every(self._settings.heartbeat_s, self._beat)),
            asyncio.create_task(_every(self._settings.sweep_s, self.sweep)),
            asyncio.create_task(self._wakes.run()),
            asyncio.create_task(self._relay_messages()),
        ]
        try:
            yield
        finally:
            for task in upkeep:
                task.cancel()
            await asyncio.gather(*upkeep, return_exceptions=True)
            await self.stop()
            await release(self._sessions, self.owner)

    async def events(self, run_id: UUID, after: int) -> AsyncIterator[ServerSentEvent]:
        """The run's events recorded after the event id after, then each new one as it
        is recorded until the run ends, as SSE whose ids are the events' ids"""
        async with aclosing(self._event_stream.read(run_id, after)) as events:
            async for event in events:
                yield ServerSentEvent(raw_data=event.data, id=str(event.id))
