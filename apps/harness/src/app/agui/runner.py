import asyncio
import contextvars
import math
import socket
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Sequence
from contextlib import aclosing, asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID, uuid4

import structlog
from ag_ui.core import RunAgentInput, RunErrorEvent, RunFinishedEvent
from fastapi.sse import ServerSentEvent
from nats.aio.msg import Msg
from nats.errors import TimeoutError as FetchTimeout
from nats.js import JetStreamContext
from nats.js.errors import NoStreamResponseError
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.agents.enums import Mode
from src.app.agui.events import cancelled, end_run, record_run, run_started, stale_end
from src.app.agui.served_agent import ServedAgent
from src.clients.jetstream import connect_jetstream, publish, put_streams
from src.clients.zumi_api import ZumiApi
from src.core.config import (
    DatabaseSettings,
    DeepResearchSettings,
    NatsSettings,
    ResearchSettings,
    RunSettings,
    SourceRefreshSettings,
    ZumiApiSettings,
)
from src.infrastructure.persistence import (
    JobKind,
    OutboxMessage,
    ResearchRefreshRetryState,
    RunChannel,
    RunErrorCode,
    RunStarted,
    RunStatus,
    ScheduledJob,
    StaleRun,
    ThreadBusy,
    UnreadableRun,
    Wake,
    claim_due_job,
    claim_pending,
    claim_stale,
    create_refresh,
    create_run,
    create_scheduled_job,
    delete_scheduled_job,
    delete_uncited_reads,
    get_run,
    get_thread_owner,
    list_expired_runs,
    list_run_events,
    listen_run_notifications,
    notify_run_pending,
    relay_outbox,
    release,
    update_cancel_requested,
    update_heartbeats,
    update_run_registered,
    update_scheduled_job,
)
from src.infrastructure.sources import ResearchSourceChecker

HARNESS_CLIENT = "harness"
"""The client of a run the harness starts for a task"""

WAKE_CLIENT = "harness-wake"
"""The client of a run the harness starts on a thread to tell it a task's news, which
a user's new run on the thread cancels"""

TOOLS_UNAVAILABLE = (
    "Zumi can't reach its tools right now, so it couldn't answer this message. "
    "Please try again."
)
"""What a run the Zumi API didn't register ends with"""


def _registered(client_id: str) -> bool:
    """Whether a run from client_id that reached pending is registered at the Zumi
    API: a user's run is, one the harness started is not"""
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
        engine: AsyncEngine,
        upkeep: AsyncEngine,
        database: DatabaseSettings,
        settings: RunSettings,
        deep_research: DeepResearchSettings,
        registration: ZumiApiSettings,
        nats: NatsSettings,
        research: ResearchSettings,
        source_refresh: SourceRefreshSettings,
        checker: ResearchSourceChecker,
        agents: Sequence[ServedAgent],
        zumi_api: ZumiApi | None,
    ) -> None:
        """Works on agents' runs in this process, apart from the requests that start
        or read them, and takes over the runs of processes that stopped"""
        self.owner = f"{socket.gethostname()}:{uuid4().hex[:8]}"
        """This process's name in run_owners: its host and a suffix new each start"""

        self._engine = engine
        """The engine on the harness's tables that requests and workers use"""

        self._upkeep = upkeep
        """The engine that marks runs alive, sweeps, relays the outbox and hands runs
        over"""

        self._database = database
        """Where to listen for run notifications"""

        self._settings = settings
        """How often to mark runs alive and sweep, and when to give up on a run"""

        self._deep_research = deep_research
        """When to give up on a deep research run"""

        self._registration = registration
        """How long registering a run may take before the sweep gives up on it"""

        self._nats = nats
        """Where the outbox is relayed to and wakes are read from"""

        self._research = research
        """How long uncited reads are kept and how often they are swept"""

        self._first_check = timedelta(days=source_refresh.first_check_days)
        """How long after a run cites a source it is first checked"""

        self._max_refresh_retries = source_refresh.max_refresh_retries
        """Most times one user's refresh of a source is sent again"""

        self._checker = checker
        """What checks whether cited sources changed"""

        self._jetstream: JetStreamContext | None = None
        """JetStream once this process connected to NATS and set its streams up"""

        self._agents = {served.name: served for served in agents}
        """The agents this process serves, by name"""

        self._kinds = {
            kind: served for served in agents for kind in served.thread_kinds
        }
        """The agent each kind of thread this process serves runs on, by kind"""

        self._zumi_api = zumi_api
        """Where runs are registered and ended, none without an MCP hub"""

        self._workers: dict[str, asyncio.Task[None]] = {}
        """The task recording each run this process works on, until the run ends"""

        self._tasks: set[asyncio.Task[None]] = set()
        """Every worker task until it stops, closing what its run held included, and
        every step in the background, such as ending a run at the Zumi API"""

        self._wakes: set[asyncio.Task[None]] = set()
        """Every wake this process started from the wakes stream, until its run ends"""

        self._cancels: set[str] = set()
        """The runs whose workers this process cancelled because someone asked"""

        self._claiming = asyncio.Lock()
        """Held while this process takes runs on, so it never takes more than it has
        free workers for"""

        self._readers: dict[str, set[asyncio.Event]] = {}
        """What wakes each reader of a run when the run records an event"""

        self._stopping = False
        """Whether this process stopped taking runs"""

    def _spawn(self, work: Coroutine[None, None, None]) -> None:
        """Runs work in a task this process waits for before it stops"""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _publish(
        self, jetstream: JetStreamContext, message: OutboxMessage
    ) -> bool:
        """Publishes the outbox message and says whether JetStream has it, setting the
        streams up again when its stream is missing"""
        log = structlog.stdlib.get_logger()
        try:
            await publish(jetstream, message)
            return True
        except NoStreamResponseError:
            log.warning(
                "a stream is missing, so it is set up again", subject=message.subject
            )
            await put_streams(
                jetstream,
                self._nats,
                self._settings.max_wake_attempts,
                self._settings.dead_after_s,
            )
        except Exception:
            log.exception("relaying an outbox message failed", outbox_id=message.id)
        return False

    async def _relay(self) -> None:
        """Publishes the outbox's messages to JetStream once this process is connected,
        deleting each JetStream acknowledged"""
        jetstream = self._jetstream
        if jetstream is not None:
            await relay_outbox(self._upkeep, partial(self._publish, jetstream))

    def _forget(self, turn: RunAgentInput, task: asyncio.Task[None]) -> None:
        """Drops the run's worker once it stopped, starts a pending run on the free
        worker, relays what its end added to the outbox and logs what the worker failed
        with"""
        if self._workers.get(turn.run_id) is task:
            del self._workers[turn.run_id]
        self._tasks.discard(task)
        self._cancels.discard(turn.run_id)
        if not self._stopping:
            self._spawn(_logged(self.claim))
        self._spawn(_logged(self._relay))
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
    ) -> None:
        """Starts the task that records the turn's run on the agent for user_id, sent
        by client_id, which asks for run tokens only when the Zumi API registered it,
        in a context of its own so a run another run starts is traced apart"""
        task = asyncio.create_task(
            record_run(
                self._engine,
                self.owner,
                served,
                turn,
                user_id,
                started_at,
                resumed,
                _registered(client_id),
                self._zumi_api,
                self._cancels,
                lambda: self._workers.pop(turn.run_id, None),
                self._first_check,
            ),
            context=contextvars.Context(),
        )
        self._workers[turn.run_id] = task
        self._tasks.add(task)
        task.add_done_callback(lambda done: self._forget(turn, done))

    async def _end_run(
        self,
        engine: AsyncEngine,
        owner: str | None,
        served: ServedAgent,
        run_id: str,
        started_at: datetime,
        event: RunFinishedEvent | RunErrorEvent,
    ) -> bool:
        """Ends a run no worker works on with event, while owner holds it or, with no
        owner, while it is registering or pending, relays what its end added to the
        outbox, then ends it at the Zumi API when it registered the run; says whether
        it ended"""
        ended = await end_run(
            engine, owner, served, run_id, started_at, event, self._first_check
        )
        if ended is not None:
            self._spawn(_logged(self._relay))
        if (
            ended is not None
            and not ended.registering
            and _registered(ended.client_id)
            and self._zumi_api is not None
        ):
            self._spawn(self._zumi_api.end_run(run_id))
        return ended is not None

    async def claim(self) -> set[str]:
        """Starts this process's free workers on the oldest pending runs of its agents
        and returns their ids"""
        started: set[str] = set()
        async with self._claiming:
            free = self._settings.max_workers - len(self._workers)
            if self._stopping or free <= 0:
                return started
            for run in await claim_pending(
                self._engine,
                self.owner,
                list(self._kinds),
                self._settings.pending_timeout_s,
                free,
            ):
                served = self._kinds[run.kind]
                if isinstance(run, UnreadableRun):
                    await self._end_run(
                        self._engine,
                        self.owner,
                        served,
                        run.id,
                        run.started_at,
                        RunErrorEvent(
                            message=run.error, code=RunErrorCode.storage_error
                        ),
                    )
                    continue
                self._work(
                    served,
                    run.input,
                    run.user_id,
                    run.started_at,
                    resumed=False,
                    client_id=run.client_id,
                )
                started.add(run.id)
        return started

    async def cancel(self, agent: str, thread_id: str, run_id: str) -> bool:
        """Ends the agent's run on the thread as cancelled while it is registering or
        waits to start, or asks the process working on it to cancel it; says whether it
        had not ended"""
        if await self._end_run(
            self._engine,
            None,
            self._agents[agent],
            run_id,
            datetime.now(UTC),
            cancelled(thread_id, run_id),
        ):
            return True
        return await update_cancel_requested(self._engine, run_id)

    async def cancel_and_wait(
        self, agent: str, thread_id: str, run_id: str, wait_s: float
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

    async def start(
        self,
        served: ServedAgent,
        thread: UUID,
        user_id: UUID,
        client_id: str,
        turn: RunAgentInput,
        user_text: str | None,
        access_token: str | None,
    ) -> None:
        """Records user_id's new run from client_id with its RUN_STARTED, as registering
        when the Zumi API is set and the caller's access_token is given, none for a run
        the harness starts, else as pending; a wake run adds that it started to the
        outbox and relays it, and a user's run first cancels each wake run it finds on
        the thread within wake_cancel_s. Then registers a registering run at the Zumi
        API as the caller, ending it as tools_unavailable when that fails, and starts
        the run here when a worker is free, else tells every process it waits"""
        registering = access_token is not None and self._zumi_api is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._settings.wake_cancel_s
        while True:
            try:
                await create_run(
                    self._engine,
                    thread,
                    client_id,
                    turn,
                    user_text,
                    RunStatus.registering if registering else RunStatus.pending,
                    served.name,
                    run_started(served.name, turn),
                    RunStarted(run_id=turn.run_id, user_id=user_id, agent=served.name)
                    if client_id == WAKE_CLIENT
                    else None,
                )
                break
            except ThreadBusy as busy:
                if (
                    client_id in (HARNESS_CLIENT, WAKE_CLIENT)
                    or loop.time() >= deadline
                ):
                    raise
                if busy.running_run_id is None:
                    continue
                if busy.client_id != WAKE_CLIENT or not await self.cancel_and_wait(
                    served.name,
                    turn.thread_id,
                    busy.running_run_id,
                    deadline - loop.time(),
                ):
                    raise
        if client_id == WAKE_CLIENT:
            self._spawn(_logged(self._relay))
        if registering:
            if not await self._zumi_api.register_run(
                turn.run_id, served.name, access_token
            ):
                await self._end_run(
                    self._engine,
                    None,
                    served,
                    turn.run_id,
                    datetime.now(UTC),
                    RunErrorEvent(
                        message=TOOLS_UNAVAILABLE, code=RunErrorCode.tools_unavailable
                    ),
                )
                return
            if not await update_run_registered(self._engine, turn.run_id):
                self._spawn(self._zumi_api.end_run(turn.run_id))
                return
        if turn.run_id not in await self.claim():
            await notify_run_pending(self._engine, turn.run_id)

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

    async def _until_ended(self, run_id: str) -> None:
        """Waits until the run ended"""
        async with aclosing(self.events(run_id, sys.maxsize)) as events:
            async for _ in events:
                pass

    async def _retry_wake(self, message: Msg, thread_id: UUID) -> None:
        """Asks JetStream for the failed wake again after wake_retry_s, or drops it with
        a warning on its last delivery"""
        if message.metadata.num_delivered < self._settings.max_wake_attempts:
            await message.nak(self._nats.wake_retry_s)
            return
        structlog.stdlib.get_logger().warning(
            "dropping a wake that failed on its last delivery", thread_id=str(thread_id)
        )
        await message.term()

    async def _wake_thread(
        self, message: Msg, wake: Wake, free: asyncio.Semaphore
    ) -> None:
        """Starts a run on the wake's thread once no run holds it, taking a slot of free
        only to start and follow it, and acknowledges, retries or drops the wake"""
        log = structlog.stdlib.get_logger()
        held = False
        beating = asyncio.create_task(
            _every(self._settings.heartbeat_s, message.in_progress)
        )
        try:
            thread = await get_thread_owner(self._engine, wake.thread_id)
            if thread is None:
                log.warning(
                    "dropping the wake of a gone thread", thread_id=str(wake.thread_id)
                )
                await message.term()
                return
            turn = RunAgentInput(
                thread_id=str(thread.id),
                run_id=str(uuid4()),
                state={},
                messages=[],
                tools=[],
                context=[],
                forwarded_props={"mode": Mode.normal},
            )
            while True:
                await free.acquire()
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
                    )
                    break
                except ThreadBusy as busy:
                    free.release()
                    held = False
                    if busy.running_run_id is not None:
                        log.info(
                            "the thread is busy, so its wake waits for its run",
                            thread_id=str(wake.thread_id),
                            run_id=busy.running_run_id,
                        )
                        await self._until_ended(busy.running_run_id)
            await self._until_ended(turn.run_id)
            run = await get_run(
                self._engine, [thread.kind], thread.user_id, turn.run_id
            )
            if run is not None and run.status in (
                RunStatus.finished,
                RunStatus.interrupted,
            ):
                await message.ack()
            else:
                await self._retry_wake(message, wake.thread_id)
        except Exception:
            log.exception("waking the thread failed", thread_id=str(wake.thread_id))
            await self._retry_wake(message, wake.thread_id)
        finally:
            beating.cancel()
            if held:
                free.release()

    async def _read_wakes(self, wakes: JetStreamContext.PullSubscription) -> None:
        """Starts a wake for each message of the wakes stream whenever fewer than
        max_workers wakes start or run, dropping those it can't read"""
        log = structlog.stdlib.get_logger()
        free = asyncio.Semaphore(self._settings.max_workers)
        while True:
            async with free:
                pass
            try:
                [message] = await wakes.fetch(1, timeout=self._settings.poll_s)
            except FetchTimeout:
                continue
            except Exception:
                log.exception("reading wakes failed")
                await asyncio.sleep(self._settings.poll_s)
                continue
            try:
                wake = Wake.model_validate_json(message.data)
            except ValidationError:
                log.exception("dropping a wake that can't be read")
                await _logged(message.term)
                continue
            task = asyncio.create_task(
                _logged(partial(self._wake_thread, message, wake, free))
            )
            self._wakes.add(task)
            task.add_done_callback(self._wakes.discard)

    async def _open_nats(self, url: str) -> None:
        """Connects to NATS, sets its streams and the wakes consumer up, trying again
        every relay_s until that works, then relays the outbox and reads wakes"""
        connection = await connect_jetstream(self._nats, url, self.owner)
        try:
            jetstream = connection.jetstream()
            while True:
                try:
                    await put_streams(
                        jetstream,
                        self._nats,
                        self._settings.max_wake_attempts,
                        self._settings.dead_after_s,
                    )
                    wakes = await jetstream.pull_subscribe_bind(
                        durable=self._nats.wakes_consumer,
                        stream=self._nats.wakes_stream,
                    )
                    break
                except Exception:
                    structlog.stdlib.get_logger().exception("setting NATS up failed")
                    await asyncio.sleep(self._nats.relay_s)
            self._jetstream = jetstream
            await _logged(self._relay)
            await self._read_wakes(wakes)
        finally:
            self._jetstream = None
            await connection.close()

    def _cancel(self, run_id: str) -> None:
        """Cancels this process's worker on the run, which ends it as cancelled"""
        if run_id in self._workers and run_id not in self._cancels:
            self._cancels.add(run_id)
            self._workers[run_id].cancel()

    async def _beat(self) -> None:
        """Marks this process's runs alive, stops the workers of the runs another
        process took and cancels the runs someone asked to cancel"""
        if not self._workers:
            return
        beat = await update_heartbeats(self._upkeep, self.owner, list(self._workers))
        for run_id in beat.lost & self._workers.keys():
            structlog.stdlib.get_logger().warning(
                "run lost to another process", run_id=run_id
            )
            self._workers[run_id].cancel()
        for run_id in beat.cancel_requested:
            self._cancel(run_id)

    async def _take_over(self) -> None:
        """Takes over the runs no process marked alive lately, as many as this process
        has free workers for: resumes them, or ends those that can't resume"""
        async with self._claiming:
            free = self._settings.max_workers - len(self._workers)
            if self._stopping or free <= 0:
                return
            for run in await claim_stale(
                self._upkeep,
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
                structlog.stdlib.get_logger().warning(
                    "run taken over", agent=served.name, run_id=run.id
                )
                ending = stale_end(run, self._settings.max_attempts)
                if ending is not None:
                    await self._end_run(
                        self._upkeep, self.owner, served, run.id, run.started_at, ending
                    )
                elif isinstance(run, StaleRun):
                    self._work(
                        served,
                        run.input,
                        run.user_id,
                        run.started_at,
                        resumed=True,
                        client_id=run.client_id,
                    )

    async def sweep(self) -> None:
        """Ends the runs whose registering outlasted every try and its margin, and those
        that waited pending_timeout_s for a worker, takes over the runs no process
        marked alive lately, then starts pending runs on the workers left"""
        registering_s = (
            self._registration.register_attempts * self._registration.register_backoff_s
            + self._registration.register_margin_s
        )
        for served in self._agents.values():
            for abandoned in await list_expired_runs(
                self._upkeep,
                served.thread_kinds,
                RunStatus.registering,
                registering_s,
            ):
                await self._end_run(
                    self._upkeep,
                    None,
                    served,
                    abandoned.id,
                    abandoned.created_at,
                    RunErrorEvent(
                        message=TOOLS_UNAVAILABLE, code=RunErrorCode.tools_unavailable
                    ),
                )
            for expired in await list_expired_runs(
                self._upkeep,
                served.thread_kinds,
                RunStatus.pending,
                self._settings.pending_timeout_s,
            ):
                await self._end_run(
                    self._upkeep,
                    None,
                    served,
                    expired.id,
                    expired.created_at,
                    RunErrorEvent(
                        message="The assistant was too busy to start this message.",
                        code=RunErrorCode.timeout,
                    ),
                )
        await self._take_over()
        await self.claim()

    async def _run_job(
        self, connection: AsyncConnection, job: ScheduledJob
    ) -> ScheduledJob | None:
        """Runs job by its kind in connection's transaction, and returns it with its new
        state and gap, none when it is to be deleted"""
        match job.kind:
            case JobKind.sweep_research_reads:
                await delete_uncited_reads(
                    connection, timedelta(days=self._research.uncited_keep_days)
                )
                return job.model_copy(update={"every": self._research.sweep_every})
            case JobKind.check_research_source:
                return await self._checker.check(connection, job)
            case JobKind.retry_research_refresh:
                user_id, source_id = job.subject.split(":", 1)
                attempts = ResearchRefreshRetryState.model_validate(job.state).attempts
                if attempts >= self._max_refresh_retries or not await create_refresh(
                    connection, UUID(user_id), UUID(source_id)
                ):
                    return None
                return job.model_copy(
                    update={
                        "state": ResearchRefreshRetryState(
                            attempts=attempts + 1
                        ).model_dump(mode="json")
                    }
                )

    async def run_jobs(self) -> None:
        """Runs each due scheduled job no other process holds, one transaction each, and
        records it as run; a job that fails is logged and due again after its gap"""
        async with self._upkeep.connect() as connection:
            while True:
                async with connection.begin():
                    job = await claim_due_job(connection)
                    if job is None:
                        return
                    try:
                        async with connection.begin_nested():
                            ran = await self._run_job(connection, job)
                    except Exception:
                        structlog.stdlib.get_logger().exception(
                            "scheduled job failed", kind=job.kind, subject=job.subject
                        )
                        ran = job
                    if ran is None:
                        await delete_scheduled_job(connection, job)
                    else:
                        await update_scheduled_job(connection, ran)

    async def _listen(self) -> None:
        """Wakes the readers of runs that record events and cancels the runs someone
        asked to cancel, listening again with backoff after the connection fails"""
        backoff_s = 1.0
        while True:
            try:
                async for channel, run_id in listen_run_notifications(
                    self._database, math.ceil(self._settings.heartbeat_s)
                ):
                    backoff_s = 1.0
                    if channel == RunChannel.cancels:
                        self._cancel(run_id)
                    if channel == RunChannel.pending:
                        self._spawn(_logged(self.claim))
                    for woken in self._readers.get(run_id, ()):
                        woken.set()
            except Exception:
                structlog.stdlib.get_logger().exception(
                    "listening for run notifications failed"
                )
            await asyncio.sleep(backoff_s)
            backoff_s = min(backoff_s * 2, self._settings.poll_s)

    async def stop(self) -> None:
        """Stops taking runs on and stops this process's workers, leaving their runs
        running for another process to take over, and waits for ended runs to close
        what they held"""
        self._stopping = True
        async with self._claiming:
            for task in self._workers.values():
                task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    @asynccontextmanager
    async def kept(self) -> AsyncIterator[None]:
        """Keeps this process's runs, scheduled jobs and, with a NATS url, the outbox
        relay and wakes going until closed, then hands its runs over"""
        await _logged(self.sweep)
        await _logged(
            partial(
                create_scheduled_job,
                self._upkeep,
                JobKind.sweep_research_reads,
                "",
                self._research.sweep_every,
            )
        )
        upkeep = [
            asyncio.create_task(self._listen()),
            asyncio.create_task(_every(self._settings.heartbeat_s, self._beat)),
            asyncio.create_task(_every(self._settings.sweep_s, self.sweep)),
            asyncio.create_task(_every(self._settings.sweep_s, self.run_jobs)),
        ]
        if self._nats.url is not None:
            upkeep.append(asyncio.create_task(self._open_nats(self._nats.url)))
            upkeep.append(asyncio.create_task(_every(self._nats.relay_s, self._relay)))
        try:
            yield
        finally:
            for task in (*self._wakes, *upkeep):
                task.cancel()
            await asyncio.gather(*self._wakes, *upkeep, return_exceptions=True)
            await self.stop()
            await release(self._upkeep, self.owner)

    async def events(self, run_id: str, after: int) -> AsyncIterator[ServerSentEvent]:
        """The run's events recorded after the event id after, then each new one as it
        is recorded until the run ends, as SSE whose ids are the events' ids"""
        woken = asyncio.Event()
        self._readers.setdefault(run_id, set()).add(woken)
        try:
            while True:
                woken.clear()
                running, events = await list_run_events(self._engine, run_id, after)
                for event in events:
                    yield ServerSentEvent(raw_data=event.data, id=str(event.id))
                    after = event.id
                if not running:
                    return
                with suppress(TimeoutError):
                    async with asyncio.timeout(self._settings.poll_s):
                        await woken.wait()
        finally:
            self._readers[run_id].discard(woken)
            if not self._readers[run_id]:
                del self._readers[run_id]
