from collections.abc import Callable
from uuid import UUID

from ag_ui.core import RunAgentInput, UserMessage
from agent_runtime import (
    MultitaskStrategy,
    RunOnOtherThread,
    ThreadChanged,
    ThreadNotFound,
    ThreadNotIdle,
    ThreadStatus,
)
from langgraph.store.base import BaseStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.enums import Mode
from src.app.agui.events import user_text
from src.app.agui.executable import Executable
from src.app.agui.run_registry import RunRegistry
from src.auth.schemas import User
from src.core.exceptions import Conflict, InvalidInput, NotFound
from src.core.runners.runner import Runner
from src.features.runs.errors import RunRefused
from src.features.runs.schemas import ForwardedProps, RunInputWrite, RunRead
from src.features.threads.enums import ThreadKind
from src.features.threads.schemas import ThreadRead
from src.features.threads.service import ThreadService
from src.shared.background_work.enums import BackgroundWork


class RunService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        runner: Runner,
        registry: RunRegistry | None,
        agents: dict[ThreadKind, Executable],
        threads: ThreadService,
        store: Callable[[], BaseStore],
    ) -> None:
        """Holds the sessions, the runner, the run registry, the agent of each thread
        kind, the thread service and the learner store"""
        self._sessions = sessions
        self._runner = runner
        self._registry = registry
        self._agents = agents
        self._threads = threads
        self._store = store

    async def _answer_to_save(
        self,
        message: UserMessage | None,
        props: ForwardedProps,
        thread: ThreadRead,
        served: Executable,
    ) -> str | None:
        """The text of the answer forwardedProps.save names, none without it; 422 for a
        save the thread or mode doesn't take, or naming no answer in the thread"""
        if props.save is None:
            return None
        if (
            message is None
            or props.mode == Mode.deep_research
            or thread.kind not in (ThreadKind.general, ThreadKind.note)
        ):
            raise InvalidInput(
                "Only a new message on a general or note thread, outside deep research "
                "mode, saves an answer"
            )
        answer = (
            None
            if served.answer_name is None
            else await self._runner.answer_text(
                thread.id,
                props.save.run_id,
                served.answer_name,
                props.save.message_id,
            )
        )
        if answer is None:
            raise InvalidInput(
                f"No answer {props.save.message_id} of run {props.save.run_id} in this "
                "thread to save"
            )
        return answer

    async def get(self, user_id: UUID, run_id: UUID) -> RunRead:
        """One of the user's runs; 404 when they have none by that id"""
        found = await self._runner.get_run(user_id, run_id)
        if found is None:
            raise NotFound(f"No run {run_id}")
        return found

    async def start(
        self,
        user: User,
        run: RunAgentInput,
        message: UserMessage | None,
        props: ForwardedProps,
        token: str,
    ) -> UUID:
        """Queues the message or the resume as a run on the user's thread, or finds it;
        422 for a non-UUID id or a misplaced refresh, 409 for a taken id or busy thread"""
        thread = await self._threads.get(user.id, run.thread_id)
        served = self._agents[thread.kind]
        try:
            run_id = UUID(run.run_id)
        except ValueError:
            run_id = None
        if run_id is None or str(run_id) != run.run_id:
            raise InvalidInput("A run id must be a UUID, lowercase with hyphens")
        saving = await self._answer_to_save(message, props, thread, served)
        found = await self._runner.get_run(user.id, run_id)
        if found is not None and found.thread_id == thread.id:
            return run_id
        if found is not None:
            raise RunRefused("The run id is taken", None)
        if (
            thread.subject == BackgroundWork.source_refresh
            and thread.kind == ThreadKind.background
        ) != (props.refresh is not None):
            raise InvalidInput(
                "A run on a source refresh thread needs forwardedProps.refresh, and no "
                "other run takes it"
            )
        interrupted_by = None
        if run.resume:
            try:
                paused = await self._runner.runtime.threads.get(thread.id)
            except ThreadNotFound:
                paused = None
            if paused is None or paused.status != ThreadStatus.interrupted:
                raise RunRefused("The action no longer waits for an answer", None)
            interrupted_by = paused.interrupted_by
        mode = props.mode if saving is None else Mode.research
        turn = RunAgentInput(
            thread_id=str(thread.id),
            run_id=run.run_id,
            messages=[]
            if message is None
            else [UserMessage(id=run.run_id, content=message.content)],
            resume=run.resume or None,
            forwarded_props={
                **props.model_dump(mode="json", exclude_none=True),
                "mode": mode,
                "force_tool": served.forced_tools.get(mode),
                "deep_research": thread.kind == ThreadKind.research,
                "subject": thread.subject if thread.kind == ThreadKind.note else None,
                "answer_to_save": saving,
            },
        )
        registered = self._registry is not None and await self._registry.register_run(
            run_id, token
        )
        written = RunInputWrite(
            turn=turn,
            user_id=user.id,
            client_id=user.client_id,
            user_text=None if message is None else user_text(message),
            registered=registered,
        )
        try:
            try:
                await self._runner.start_run(
                    served.name,
                    written,
                    multitask_strategy=MultitaskStrategy.reject,
                    interrupted_by=interrupted_by,
                )
            except ThreadNotIdle as error:
                if (
                    error.active_run_id is None
                    or not (
                        await self._runner.runtime.runs.get(error.active_run_id)
                    ).yields
                ):
                    raise
                await self._runner.start_run(
                    served.name,
                    written,
                    multitask_strategy=MultitaskStrategy.enqueue,
                    interrupted_by=interrupted_by,
                )
        except (RunOnOtherThread, ThreadChanged) as error:
            if registered and self._registry is not None:
                await self._registry.end_run(run_id)
            raise RunRefused(
                "The run id is taken"
                if isinstance(error, RunOnOtherThread)
                else "The action no longer waits for an answer",
                None,
            ) from error
        except ThreadNotIdle as error:
            if registered and self._registry is not None:
                await self._registry.end_run(run_id)
            raise RunRefused(
                "Another run is running on this thread", error.active_run_id
            ) from error
        return run_id

    async def cancel(self, run: RunRead) -> None:
        """Cancels the user's run; 409 when it already ended"""
        if (await self._runner.runtime.runs.get(run.id)).ended_at is not None:
            raise Conflict(f"Run {run.id} already ended")
        await self._runner.runtime.runs.cancel(run.id)
