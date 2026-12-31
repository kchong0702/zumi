from collections.abc import Mapping
from functools import cache
from pathlib import Path
from string import Template
from typing import Any
from uuid import UUID, uuid5

from ag_ui.core import ImagePart, RunAgentInput, TextInputContent, UserMessage
from agent_runtime import (
    MultitaskStrategy,
    RunOnOtherThread,
    RunStatus,
    ThreadNotFound,
    ThreadNotIdle,
    ThreadStatus,
)
from agent_runtime import RunRead as RuntimeRunRead
from deepagents.middleware.async_subagents import (
    _UNFINISHED_STATUSES,
    _check_event,
    _notification_message,
    _task_status,
)
from langchain_core.messages import BaseMessage
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7
from z0_guardrail import untrusted

from src.agents.prompt import read_prompt
from src.core.exceptions import Conflict, NotFound
from src.core.runners.runner import Runner
from src.features.runs.constants import HARNESS_CLIENT, RESEARCH
from src.features.runs.enums import RunErrorCode
from src.features.runs.errors import ResearchOff
from src.features.runs.repository import list_runs
from src.features.runs.schemas import RunInputWrite, RunRead, UserSettings, user_text
from src.features.tasks.repository import list_task_threads, list_user_contents
from src.features.tasks.schemas import (
    RunCreate,
    TaskRunRead,
    TaskThreadMetadata,
    TaskThreadRead,
)
from src.features.threads.enums import ThreadKind
from src.features.threads.repository import get_or_create_thread, get_thread
from src.infrastructure.sources.urls import links

RESEARCH_GRAPH = "sothoth"
"""The graph a task's runs run on"""


@cache
def _cut_prompt() -> Template:
    """What Zumi is told after a report cut to fit"""
    return Template(read_prompt(Path(__file__).parent / "prompts/report_cut.md"))


def _task_run(run: RunRead, kept: RuntimeRunRead) -> TaskRunRead:
    """The run as the Agent Protocol shows it, from what the harness and the runtime
    keep of it"""
    if run.status == RunStatus.error:
        status = (
            "timeout"
            if run.error_code in ("timeout", RunErrorCode.call_timeout)
            else "error"
        )
    else:
        status = {
            RunStatus.queued: "pending",
            RunStatus.pending: "pending",
            RunStatus.running: "running",
            RunStatus.interrupted: "success",
            RunStatus.success: "success",
            RunStatus.cancelled: "interrupted",
        }[run.status]
    return TaskRunRead(
        run_id=run.id,
        thread_id=run.thread_id,
        assistant_id=kept.graph_id,
        created_at=run.created_at,
        updated_at=kept.ended_at or kept.started_at or kept.created_at,
        status=status,
        metadata={},
        multitask_strategy={
            MultitaskStrategy.reject: "reject",
            MultitaskStrategy.now: "interrupt",
        }.get(kept.multitask_strategy, "enqueue"),
    )


class TaskService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        runner: Runner,
        max_report_chars: int,
    ) -> None:
        """Holds the sessions, the runner and how much of a report Zumi is shown"""
        self._sessions = sessions
        self._runner = runner
        self._max_report_chars = max_report_chars

    def _report(self, answer: str) -> str:
        """answer inside <result untrusted>, cut to max_report_chars with a note saying
        so when longer"""
        shown = untrusted("result", answer[: self._max_report_chars])
        if len(answer) <= self._max_report_chars:
            return shown
        return (
            f"{shown}\n"
            f"{_cut_prompt().substitute(max_report_chars=self._max_report_chars)}"
        )

    async def _thread_read(self, row: Row[Any]) -> TaskThreadRead:
        """The task thread as the Agent Protocol shows it, its latest run's report as
        its last message"""
        latest = (await self._runner.latest_runs([row.id])).get(row.id)
        try:
            status = (await self._runner.runtime.threads.get(row.id)).status
        except ThreadNotFound:
            status = ThreadStatus.idle
        return TaskThreadRead(
            thread_id=row.id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            metadata=TaskThreadMetadata(parent_thread_id=row.parent_thread_id),
            status="error"
            if status == ThreadStatus.idle
            and latest is not None
            and latest.status == RunStatus.error
            else status.value,
            values={
                "messages": [{"type": "ai", "content": self._report(latest.answer)}]
                if latest is not None and latest.answer
                else []
            },
            interrupts={},
        )

    async def _owned(self, user_id: UUID, thread_id: UUID) -> Row[Any]:
        """The user's task thread; 404 when they have none by that id"""
        found = await list_task_threads(self._sessions, user_id, [thread_id], 1, 0)
        if not found:
            raise NotFound(f"No task thread {thread_id}")
        return found[0]

    async def create_thread(
        self, user_id: UUID, parent_thread_id: UUID
    ) -> TaskThreadRead:
        """A new task thread of the user's thread parent_thread_id; 404 when that
        thread isn't theirs"""
        if await get_thread(self._sessions, user_id, parent_thread_id) is None:
            raise NotFound(f"No thread {parent_thread_id}")
        thread = await get_or_create_thread(
            self._sessions,
            user_id,
            ThreadKind.research,
            None,
            parent_thread_id,
            uuid7(),
        )
        return await self._thread_read(await self._owned(user_id, thread.id))

    async def search(
        self, user_id: UUID, ids: list[UUID] | None, limit: int, offset: int
    ) -> list[TaskThreadRead]:
        """A page of the user's task threads, newest first, only those in ids when
        given"""
        return [
            await self._thread_read(row)
            for row in await list_task_threads(
                self._sessions, user_id, ids, limit, offset
            )
        ]

    async def get_thread(self, user_id: UUID, thread_id: UUID) -> TaskThreadRead:
        """One of the user's task threads; 404 when they have none by that id"""
        return await self._thread_read(await self._owned(user_id, thread_id))

    async def create_run(
        self, user_id: UUID, thread_id: UUID, zumi_run_id: UUID, run: RunCreate
    ) -> TaskRunRead:
        """Queues Sothoth on the message once per message of zumi_run_id, else returns
        that run; 404 for another graph, 409 with Research off or busy"""
        if run.assistant_id != RESEARCH_GRAPH:
            raise NotFound(f"No assistant {run.assistant_id}")
        parent = (await self._owned(user_id, thread_id)).parent_thread_id
        latest = (await self._runner.latest_runs([parent])).get(parent)
        settings = (
            UserSettings()
            if latest is None
            else await self._runner.user_settings(latest.id)
        )
        if RESEARCH in settings.capabilities_off:
            raise ResearchOff
        typed = await list_user_contents(self._sessions, parent)
        text = run.input.messages[0].content
        content = [
            TextInputContent(text=text),
            *{
                part.source.value: part
                for sent in typed
                if not isinstance(sent, str)
                for part in sent
                if isinstance(part, ImagePart) and f"asset:{part.source.value}" in text
            }.values(),
        ]
        run_id = str(uuid5(parent, f"{zumi_run_id}/{text}"))
        try:
            created = await self._runner.start_run(
                RESEARCH_GRAPH,
                RunInputWrite(
                    turn=RunAgentInput(
                        thread_id=str(thread_id),
                        run_id=run_id,
                        state={},
                        messages=[UserMessage(id=run_id, content=content)],
                        tools=[],
                        context=[],
                        forwarded_props={
                            "deep_research": True,
                            "pasted_links": sorted(
                                {
                                    link
                                    for sent in typed
                                    for link in links(user_text(sent))
                                }
                            ),
                            **settings.model_dump(mode="json"),
                        },
                    ),
                    user_id=user_id,
                    client_id=HARNESS_CLIENT,
                    user_content=content,
                    registered=False,
                ),
                multitask_strategy={
                    "reject": MultitaskStrategy.reject,
                    "interrupt": MultitaskStrategy.now,
                    "enqueue": MultitaskStrategy.enqueue,
                }[run.multitask_strategy],
            )
        except ThreadNotIdle as error:
            raise Conflict(f"Thread {thread_id} has a run") from error
        except RunOnOtherThread:
            existing = await self._runner.runtime.runs.get(UUID(run_id))
            [kept] = await list_runs(self._sessions, [existing], user_id)
            return _task_run(kept, existing)
        [kept] = await list_runs(self._sessions, [created.run], user_id)
        return _task_run(kept, created.run)

    async def list_runs(
        self, user_id: UUID, thread_id: UUID, limit: int, offset: int
    ) -> list[TaskRunRead]:
        """A page of the runs of the user's task thread, newest first"""
        await self._owned(user_id, thread_id)
        kept = (
            await self._runner.runtime.runs.list(
                thread_ids=[thread_id], page_size=offset + limit
            )
        ).runs[offset:]
        read = {run.id: run for run in await list_runs(self._sessions, kept, user_id)}
        return [_task_run(read[run.run_id], run) for run in kept]

    async def _run(self, user_id: UUID, thread_id: UUID, run_id: UUID) -> RunRead:
        """A run of the user's task thread; 404 when it has none by that id"""
        await self._owned(user_id, thread_id)
        found = await self._runner.get_run(user_id, run_id)
        if found is None or found.thread_id != thread_id:
            raise NotFound(f"No run {run_id} on thread {thread_id}")
        return found

    async def get_run(
        self, user_id: UUID, thread_id: UUID, run_id: UUID
    ) -> TaskRunRead:
        """A run of the user's task thread; 404 when it has none by that id"""
        run = await self._run(user_id, thread_id, run_id)
        return _task_run(run, await self._runner.runtime.runs.get(run_id))

    async def cancel(self, user_id: UUID, thread_id: UUID, run_id: UUID) -> None:
        """Cancels a run of the user's task thread; 409 when it already ended"""
        await self._run(user_id, thread_id, run_id)
        if (await self._runner.runtime.runs.get(run_id)).ended_at is not None:
            raise Conflict(f"Run {run_id} already ended")
        await self._runner.runtime.runs.cancel(run_id)

    async def news(
        self,
        user_id: UUID,
        task_id: UUID,
        message_id: UUID,
        values: Mapping[str, Any],
    ) -> BaseMessage | dict[str, Any] | None:
        """deepagents' notification, as message_id, of how the user's task changed
        since Zumi's state values last saw it; none without news"""
        kept = next(
            (m for m in values.get("messages", []) if m.id == str(message_id)), None
        )
        if kept is not None:
            return kept
        task = values.get("async_tasks", {}).get(str(task_id))
        if task is None or task["status"] not in _UNFINISHED_STATUSES:
            return None
        row = await self._owned(user_id, task_id)
        latest = (await self._runner.latest_runs([task_id]))[task_id]
        run = _task_run(latest, await self._runner.runtime.runs.get(latest.id))
        thread = (await self._thread_read(row)).model_dump(mode="json")
        shown = run.model_dump(mode="json")
        status = _task_status(shown, thread)
        event = (
            None
            if status == task["status"]
            else _check_event(task, shown, thread, status)
        )
        if event is None:
            return None
        return {**_notification_message(event), "id": str(message_id)}
