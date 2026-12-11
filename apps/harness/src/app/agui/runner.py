import asyncio
import math
import socket
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Sequence
from contextlib import aclosing, asynccontextmanager, suppress
from datetime import UTC, datetime
from uuid import UUID, uuid4

import structlog
from ag_ui.core import RunAgentInput, UserMessage
from fastapi.sse import ServerSentEvent
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.enums import Mode
from src.agents.zumi.async_tasks import notification_id, task_notification
from src.app.agui.events import end_run, record_run, run_started, stale_end
from src.app.agui.served_agent import ServedAgent
from src.clients.zumi_api import ZumiApi
from src.core.config import DatabaseSettings, DeepResearchSettings, RunSettings
from src.infrastructure.persistence import (
    RunChannel,
    RunExists,
    StaleRun,
    TaskNotification,
    ThreadBusy,
    claim_stale,
    create_run,
    delete_task_notifications,
    list_run_events,
    list_task_notifications,
    listen_run_notifications,
    release,
    update_cancel_requested,
    update_heartbeats,
)

HARNESS_CLIENT = "harness"
"""The client of a run the harness starts for a task"""

WAKE_CLIENT = "harness-wake"
"""The client of a run the harness starts to tell an agent how its task's run ended,
which a user's new run on the thread cancels"""


async def _every(seconds: float, step: Callable[[], Awaitable[None]]) -> None:
    """Runs step every seconds, logging any step that fails and carrying on"""
    while True:
        await asyncio.sleep(seconds)
        try:
            await step()
        except Exception:
            structlog.stdlib.get_logger().exception("run upkeep failed")


class RunnerFull(Exception):
    def __init__(self, retry_after_s: int) -> None:
        """Says how long to wait before starting a run on this process again"""
        super().__init__("this process works on as many runs as it may")
        self.retry_after_s = retry_after_s


class Runner:
    def __init__(
        self,
        engine: AsyncEngine,
        upkeep: AsyncEngine,
        database: DatabaseSettings,
        settings: RunSettings,
        deep_research: DeepResearchSettings,
        agents: Sequence[ServedAgent],
        zumi_api: ZumiApi | None,
    ) -> None:
        """Works on agents' runs in this process, apart from the requests that start
        or read them, and takes over the runs of processes that stopped"""
        self.owner = f"{socket.gethostname()}:{uuid4().hex[:8]}"
        """This process's name in runs.owner: its host and a suffix new each start"""

        self._engine = engine
        """The engine on the harness's tables that requests and workers use"""

        self._upkeep = upkeep
        """The engine that marks runs alive, sweeps and hands runs over"""

        self._database = database
        """Where to listen for run notifications"""

        self._settings = settings
        """How often to mark runs alive and sweep, and when to give up on a run"""

        self._deep_research = deep_research
        """When to give up on a deep research run, and how much of its report Zumi is
        told"""

        self._agents = {served.name: served for served in agents}
        """The agents this process serves, by name"""

        self._zumi_api = zumi_api
        """Where runs are registered and ended, none without an MCP hub"""

        self._workers: dict[str, asyncio.Task[None]] = {}
        """The task recording each run this process works on, until the run ends"""

        self._tasks: set[asyncio.Task[None]] = set()
        """Every worker task until it stops, closing what its run held included, and
        every run the sweep ended until the Zumi API hears of it"""

        self._cancels: set[str] = set()
        """The runs whose workers this process cancelled because someone asked"""

        self._starting = 0
        """How many runs this process is recording before it works on them"""

        self._readers: dict[str, set[asyncio.Event]] = {}
        """What wakes each reader of a run when the run records an event"""

        self._stopping = False
        """Whether this process stopped taking runs"""

    def _spawn(self, work: Coroutine[None, None, None]) -> None:
        """Runs work in a task this process waits for before it stops"""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _forget(self, turn: RunAgentInput, task: asyncio.Task[None]) -> None:
        """Drops the run's worker once it stopped, logging what it failed with, and,
        unless the process stopped it, tells the parent threads the news they are
        owed, the run's end included"""
        if self._workers.get(turn.run_id) is task:
            del self._workers[turn.run_id]
        self._tasks.discard(task)
        self._cancels.discard(turn.run_id)
        if task.cancelled():
            return
        if error := task.exception():
            structlog.stdlib.get_logger().error(
                "run worker failed", run_id=turn.run_id, exc_info=error
            )
        self._spawn(self._wake_owed())

    def _work(
        self,
        served: ServedAgent,
        turn: RunAgentInput,
        user_id: UUID,
        started_at: datetime,
        resumed: bool,
        access_token: str | None,
        client_id: str,
    ) -> None:
        """Starts the task that records the turn's run on the agent for user_id as the
        caller with access_token, sent by client_id"""
        task = asyncio.create_task(
            record_run(
                self._engine,
                self.owner,
                served,
                turn,
                user_id,
                started_at,
                resumed,
                access_token,
                client_id in (HARNESS_CLIENT, WAKE_CLIENT),
                self._zumi_api,
                self._cancels,
                lambda: self._workers.pop(turn.run_id, None),
            )
        )
        self._workers[turn.run_id] = task
        self._tasks.add(task)
        task.add_done_callback(lambda done: self._forget(turn, done))

    async def _wake_ended(self, run_id: str) -> bool:
        """Cancels the wake run and says whether it ended within wake_cancel_s"""
        await update_cancel_requested(self._engine, run_id)
        try:
            async with asyncio.timeout(self._settings.wake_cancel_s):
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
        """Records user_id's new run from client_id and works on it with access_token,
        none for a run the harness starts; a user's run first cancels a wake run on the
        thread. Raises RunnerFull at max_workers"""
        if len(self._workers) + self._starting >= self._settings.max_workers:
            raise RunnerFull(self._settings.retry_after_s)

        async def record() -> None:
            """Records the run as running"""
            await create_run(
                self._engine,
                thread,
                client_id,
                turn,
                user_text,
                self.owner,
                served.name,
                run_started(served.name, turn),
            )

        self._starting += 1
        try:
            try:
                await record()
            except ThreadBusy as busy:
                if (
                    client_id in (HARNESS_CLIENT, WAKE_CLIENT)
                    or busy.client_id != WAKE_CLIENT
                    or busy.running_run_id is None
                    or not await self._wake_ended(busy.running_run_id)
                ):
                    raise
                await record()
        finally:
            self._starting -= 1
        self._work(
            served,
            turn,
            user_id,
            datetime.now(UTC),
            resumed=False,
            access_token=access_token,
            client_id=client_id,
        )

    async def start_task(
        self,
        agent: str,
        thread: UUID,
        user_id: UUID,
        turn: RunAgentInput,
        user_text: str | None,
    ) -> bool:
        """Starts user_id's run of the agent on the thread as the harness, with the
        user's text for the transcript; false when this process has no free worker"""
        try:
            await self.start(
                self._agents[agent],
                thread,
                user_id,
                HARNESS_CLIENT,
                turn,
                user_text,
                None,
            )
        except RunnerFull:
            return False
        return True

    async def _wake(self, owed: TaskNotification) -> None:
        """Tells the agent of the parent thread how the task's run ended, in a run on
        that thread, and forgets the news once a run carries it; a busy parent hears of
        it at its next run, and a full or stopping process leaves it to the sweep"""
        try:
            if self._stopping:
                return
            told = task_notification(
                str(owed.task_id), owed.run, self._deep_research.max_report_chars
            )
            if told is not None:
                turn = RunAgentInput(
                    thread_id=str(owed.parent.id),
                    run_id=notification_id(owed.run),
                    state={},
                    messages=[
                        UserMessage(id=notification_id(owed.run), content=told.text)
                    ],
                    tools=[],
                    context=[],
                    forwarded_props={"mode": Mode.normal},
                )
                with suppress(RunExists):
                    await self.start(
                        self._agents[owed.parent.agent],
                        owed.parent.id,
                        owed.parent.user_id,
                        WAKE_CLIENT,
                        turn,
                        None,
                        None,
                    )
            await delete_task_notifications(self._engine, [owed.run.id])
        except (RunnerFull, ThreadBusy):
            structlog.stdlib.get_logger().info(
                "the parent thread hears of the run at its next run or sweep",
                run_id=owed.run.id,
            )
        except Exception:
            structlog.stdlib.get_logger().exception(
                "telling the parent thread failed", run_id=owed.run.id
            )

    async def _wake_owed(self) -> None:
        """Tells the agents of parent threads how each run whose news they haven't
        heard ended, one at a time"""
        for owed in await list_task_notifications(self._engine, list(self._agents)):
            await self._wake(owed)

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

    async def sweep(self) -> None:
        """Takes over the runs no process marked alive lately, as many as this process
        has free workers for: resumes them, or ends those that can't resume; then tells
        the parent threads the news they are owed"""
        free = self._settings.max_workers - len(self._workers) - self._starting
        if free <= 0:
            return
        for run in await claim_stale(
            self._upkeep,
            self.owner,
            list(self._agents),
            self._settings.dead_after_s,
            self._settings.resume_within_s,
            self._deep_research.resume_within_s,
            free,
        ):
            if run.id in self._workers:
                continue
            structlog.stdlib.get_logger().warning(
                "run taken over", agent=run.agent, run_id=run.id
            )
            served = self._agents[run.agent]
            ending = stale_end(run, self._settings.max_attempts)
            if ending is not None:
                ended = await end_run(self._upkeep, self.owner, served, run, ending)
                if (
                    ended
                    and self._zumi_api is not None
                    and not (
                        isinstance(run, StaleRun)
                        and run.client_id in (HARNESS_CLIENT, WAKE_CLIENT)
                    )
                ):
                    self._spawn(self._zumi_api.end_run(run.id))
            elif isinstance(run, StaleRun):
                self._work(
                    served,
                    run.input,
                    run.user_id,
                    run.created_at,
                    resumed=True,
                    access_token=None,
                    client_id=run.client_id,
                )
        await self._wake_owed()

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
                    for woken in self._readers.get(run_id, ()):
                        woken.set()
            except Exception:
                structlog.stdlib.get_logger().exception(
                    "listening for run notifications failed"
                )
            await asyncio.sleep(backoff_s)
            backoff_s = min(backoff_s * 2, self._settings.poll_s)

    async def stop(self) -> None:
        """Stops this process's workers, leaving their runs running for another process
        to take over, and waits for ended runs to close what they held"""
        self._stopping = True
        for task in self._workers.values():
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    @asynccontextmanager
    async def kept(self) -> AsyncIterator[None]:
        """Takes over stale runs, then listens, marks this process's runs alive and
        sweeps until closed; then stops the workers and hands their runs over"""
        try:
            await self.sweep()
        except Exception:
            structlog.stdlib.get_logger().exception("run upkeep failed")
        upkeep = [
            asyncio.create_task(self._listen()),
            asyncio.create_task(_every(self._settings.heartbeat_s, self._beat)),
            asyncio.create_task(_every(self._settings.sweep_s, self.sweep)),
        ]
        try:
            yield
        finally:
            for task in upkeep:
                task.cancel()
            await asyncio.gather(*upkeep, return_exceptions=True)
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
