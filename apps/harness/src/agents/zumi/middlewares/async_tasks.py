import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from string import Template
from typing import Any, Literal, override
from uuid import UUID, uuid5

from ag_ui.core import (
    FileSource,
    ImagePart,
    InputContent,
    RunAgentInput,
    TextInputContent,
    UserMessage,
)
from agent_runtime import RunStatus
from deepagents.middleware.async_subagents import (
    AsyncSubAgentState,
    AsyncTask,
    CancelAsyncTaskSchema,
    CheckAsyncTaskSchema,
    ListAsyncTasksSchema,
    StartAsyncTaskSchema,
    UpdateAsyncTaskSchema,
)
from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain.tools import ToolRuntime
from langchain_core.messages import (
    HumanMessage,
    ToolMessage,
    add_notification_metadata,
)
from langchain_core.tools import StructuredTool
from langgraph.runtime import Runtime
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7
from z0_guardrail import untrusted

from src.agents.middlewares import named_pictures
from src.agents.prompt import read_prompt
from src.agents.zumi.tools import user_links
from src.core.config import DeepResearchSettings
from src.core.runners.runner import Runner
from src.features.runs.constants import HARNESS_CLIENT
from src.features.runs.enums import RunErrorCode
from src.features.runs.repository import list_runs
from src.features.runs.schemas import RunInputWrite, RunRead, UserSettings
from src.features.threads.enums import ThreadKind
from src.features.threads.repository import get_or_create_thread, get_thread_user

RESEARCH_AGENT = "research-agent"
"""The research agent's name as Zumi knows it, the only subagent_type a task takes"""

RESEARCH_GRAPH = "sothoth"
"""The graph a task's runs run on"""


def task_status(run: RunRead) -> str:
    """The status of a task whose thread's latest run is run, as deepagents names it"""
    if run.status == RunStatus.error:
        return (
            "timeout"
            if run.error_code in ("timeout", RunErrorCode.call_timeout)
            else "error"
        )
    return {
        RunStatus.queued: "pending",
        RunStatus.pending: "pending",
        RunStatus.running: "running",
        RunStatus.interrupted: "waiting",
        RunStatus.success: "success",
        RunStatus.cancelled: "cancelled",
    }[run.status]


@cache
def _cut_prompt() -> Template:
    """What Zumi is told after a report cut to fit"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/middlewares/report_cut.md")
    )


def _report(answer: str, max_chars: int) -> str:
    """answer inside <result untrusted>, cut to max_chars characters with a note
    saying so when longer"""
    shown = untrusted("result", answer[:max_chars])
    if len(answer) <= max_chars:
        return shown
    return f"{shown}\n{_cut_prompt().substitute(max_report_chars=max_chars)}"


@cache
def _notification_prompt() -> Template:
    """What Zumi is told when a task's run ends"""
    return Template(
        read_prompt(
            Path(__file__).parents[1] / "prompts/middlewares/task_notification.md"
        )
    )


def task_notification(
    task_id: str, run: RunRead, max_report_chars: int
) -> HumanMessage | None:
    """What Zumi is told of how the task's latest run ended, with up to
    max_report_chars of its report; none while it waits to start or runs"""
    status = task_status(run)
    if status in ("pending", "running"):
        return None
    event = {
        "task_id": task_id,
        "agent_name": RESEARCH_AGENT,
        "status": status,
        "run_id": str(run.id),
    }
    return add_notification_metadata(
        HumanMessage(
            _notification_prompt().substitute(
                task_id=task_id,
                agent_name=RESEARCH_AGENT,
                status=status,
                result=f"{_report(run.answer, max_report_chars)}\n"
                if status == "success" and run.answer
                else "",
            )
        ),
        source="async_subagent",
        data=event,
    )


def _now() -> str:
    """The time now, as deepagents writes a task's times"""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _turn(
    thread_id: UUID, content: str | list[InputContent], run_id: str, **props: object
) -> RunAgentInput:
    """A new deep research run, run_id, on the thread with content as its message and
    props added to its forwardedProps"""
    return RunAgentInput(
        thread_id=str(thread_id),
        run_id=run_id,
        state={},
        messages=[UserMessage(id=run_id, content=content)],
        tools=[],
        context=[],
        forwarded_props={"deep_research": True, **props},
    )


async def _started(runner: Runner, thread_id: UUID) -> str:
    """pending while the thread's latest run waits for a worker, else running"""
    run = (await runner.latest_runs([thread_id]))[thread_id]
    return "pending" if run.status == RunStatus.pending else "running"


async def _start(runner: Runner, user_id: UUID, turn: RunAgentInput, text: str) -> None:
    """Starts the turn on the research agent as the harness, with text for the
    transcript"""
    await runner.start_run(
        RESEARCH_GRAPH,
        RunInputWrite(
            turn=turn,
            user_id=user_id,
            client_id=HARNESS_CLIENT,
            user_text=text,
            registered=False,
        ),
    )


async def start_research_task(
    sessions: async_sessionmaker[AsyncSession],
    runner: Runner,
    parent_thread_id: UUID,
    description: str,
    pictures: list[dict],
    pasted_links: list[str],
    key: str,
    settings: UserSettings,
) -> AsyncTask:
    """Queues the research agent on description and pictures, given pasted_links as the
    user's, as a task of parent_thread_id with the user's settings, once per key"""
    user_id = await get_thread_user(sessions, parent_thread_id)
    thread = await get_or_create_thread(
        sessions,
        user_id,
        ThreadKind.research,
        None,
        parent_thread_id,
        uuid5(parent_thread_id, key),
    )
    turn = _turn(
        thread.id,
        [
            TextInputContent(text=description),
            *(
                ImagePart(
                    source=FileSource(
                        type="file",
                        value=picture["file_id"],
                        provider="zumi",
                        mime_type=picture["mime_type"],
                    ),
                    metadata={"filename": picture["extras"]["filename"]},
                )
                for picture in pictures
            ),
        ],
        str(thread.id),
        pasted_links=pasted_links,
        **settings.model_dump(mode="json"),
    )
    await _start(runner, user_id, turn, description)
    now = _now()
    return AsyncTask(
        task_id=str(thread.id),
        agent_name=RESEARCH_AGENT,
        thread_id=str(thread.id),
        run_id=turn.run_id,
        status=await _started(runner, thread.id),
        created_at=now,
        last_checked_at=now,
        last_updated_at=now,
    )


def started_text(task: AsyncTask) -> str:
    """What Zumi is told once it started task"""
    return (
        f"Started the task. task_id: {task['task_id']}"
        if task["status"] == "running"
        else "Queued the task, which starts when the harness has a free worker."
        f" task_id: {task['task_id']}"
    )


def _seen(task: AsyncTask, run: RunRead) -> AsyncTask:
    """task as its thread's latest run, run, shows it now"""
    status = task_status(run)
    now = _now()
    changed = status != task["status"] or str(run.id) != task["run_id"]
    return {
        **task,
        "run_id": str(run.id),
        "status": status,
        "last_checked_at": now,
        "last_updated_at": now if changed else task["last_updated_at"],
    }


async def moved_on(
    runner: Runner, tasks: Mapping[str, AsyncTask]
) -> dict[str, RunRead]:
    """The latest run of each of tasks that was pending, running or waiting when last
    seen and whose thread's latest run moved on since, by task id"""
    open_tasks = {
        task_id: task
        for task_id, task in tasks.items()
        if task["status"] in ("pending", "running", "waiting")
    }
    latest = await runner.latest_runs(
        [UUID(task["thread_id"]) for task in open_tasks.values()]
    )
    return {
        task_id: latest[UUID(task["thread_id"])]
        for task_id, task in open_tasks.items()
        if task_status(latest[UUID(task["thread_id"])]) != task["status"]
        or str(latest[UUID(task["thread_id"])].id) != task["run_id"]
    }


async def cancel_research_task(
    runner: Runner, thread_id: UUID, run_id: UUID, wait_s: float
) -> None:
    """Cancels the task thread's runs and waits up to wait_s for its run to end"""
    await runner.runtime.threads.cancel(thread_id)
    try:
        async with asyncio.timeout(wait_s):
            await runner.runtime.runs.join(run_id)
    except TimeoutError:
        pass


def _with_report(text: str, status: str, run: RunRead, max_chars: int) -> str:
    """text, followed on a new line by up to max_chars of the run's report once the
    task succeeded with one"""
    if status != "success" or not run.answer:
        return text
    return f"{text}\n{_report(run.answer, max_chars)}"


def _told(runtime: ToolRuntime, text: str, tasks: Mapping[str, AsyncTask]) -> Command:
    """The tool's answer text, with the tasks it saw or changed recorded"""
    return Command(
        update={
            "messages": [ToolMessage(text, tool_call_id=runtime.tool_call_id)],
            "async_tasks": dict(tasks),
        }
    )


class AsyncTasksMiddleware(AgentMiddleware[AsyncSubAgentState]):
    state_schema = AsyncSubAgentState

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        runner: Runner,
        settings: DeepResearchSettings,
        cancel_wait_s: float,
    ) -> None:
        """Gives Zumi deepagents' async task tools over the research agent's deep
        research threads, and tells it when a task's run ends"""
        super().__init__()
        self._sessions = sessions
        """Sessions on the harness's tables, which hold each task's thread"""

        self._runner = runner
        """Starts, cancels and reads a task's runs"""

        self._settings = settings
        """How much of a report Zumi is shown"""

        self._cancel_wait_s = cancel_wait_s
        """Longest cancel_async_task waits for the task's run to end"""

        self.tools = [
            StructuredTool.from_function(
                coroutine=self._start,
                name="start_async_task",
                description="Starts the research agent on a deep research task in "
                "the background and returns its task_id at once. The task is pending "
                "until the harness has a free worker. The research agent "
                "first asks the user to approve its research plan, then researches "
                "in rounds and writes a cited report. You are told when the task "
                "waits for the user, ends or fails, so don't check it to see.",
                infer_schema=False,
                args_schema=StartAsyncTaskSchema,
            ),
            StructuredTool.from_function(
                coroutine=self._check,
                name="check_async_task",
                description="Reads a task's status now and, once it succeeded, its "
                "report.",
                infer_schema=False,
                args_schema=CheckAsyncTaskSchema,
            ),
            StructuredTool.from_function(
                coroutine=self._update,
                name="update_async_task",
                description="Sends an ended task a follow-up, which the research "
                "agent researches on the same thread, asking the user to approve a "
                "new plan first. A task that is pending, running or waiting takes "
                "none.",
                infer_schema=False,
                args_schema=UpdateAsyncTaskSchema,
            ),
            StructuredTool.from_function(
                coroutine=self._cancel,
                name="cancel_async_task",
                description="Cancels a pending or running task. A task waiting for "
                "the user ends when they discard its plan.",
                infer_schema=False,
                args_schema=CancelAsyncTaskSchema,
            ),
            StructuredTool.from_function(
                coroutine=self._list,
                name="list_async_tasks",
                description="Lists the tasks you started with their statuses now, "
                "only those of status_filter when given.",
                infer_schema=False,
                args_schema=ListAsyncTasksSchema,
            ),
        ]

    async def _start(
        self, description: str, subagent_type: str, runtime: ToolRuntime
    ) -> str | Command:
        """start_async_task"""
        if subagent_type != RESEARCH_AGENT:
            return f"There is no {subagent_type}: the only subagent_type is {RESEARCH_AGENT}"
        task = await start_research_task(
            self._sessions,
            self._runner,
            UUID(runtime.config["configurable"]["thread_id"]),
            description,
            named_pictures(runtime.state["messages"], description),
            user_links(runtime.state["messages"]),
            f"{runtime.config['metadata']['run_id']}/{runtime.tool_call_id}",
            UserSettings.model_validate(runtime.config["configurable"]),
        )
        return _told(runtime, started_text(task), {task["task_id"]: task})

    async def _latest(
        self, task_id: str, runtime: ToolRuntime
    ) -> tuple[AsyncTask, RunRead] | str:
        """The tracked task and its thread's latest run, or why there is none"""
        task = (runtime.state.get("async_tasks") or {}).get(task_id)
        if task is None:
            return f"No task {task_id}: pass the task_id start_async_task returned"
        thread_id = UUID(task["thread_id"])
        return task, (await self._runner.latest_runs([thread_id]))[thread_id]

    async def _check(self, task_id: str, runtime: ToolRuntime) -> str | Command:
        """check_async_task"""
        found = await self._latest(task_id, runtime)
        if isinstance(found, str):
            return found
        task, run = found
        seen = _seen(task, run)
        return _told(
            runtime,
            _with_report(
                f"Status: {seen['status']}",
                seen["status"],
                run,
                self._settings.max_report_chars,
            ),
            {task_id: seen},
        )

    async def _update(
        self, task_id: str, message: str, runtime: ToolRuntime
    ) -> str | Command:
        """update_async_task"""
        found = await self._latest(task_id, runtime)
        if isinstance(found, str):
            return found
        task, run = found
        seen = _seen(task, run)
        if seen["status"] in ("pending", "running", "waiting"):
            return _told(
                runtime,
                f"The task is {seen['status']}, so it takes no follow-up yet.",
                {task_id: seen},
            )
        thread_id = UUID(task["thread_id"])
        turn = _turn(
            thread_id,
            message,
            str(uuid7()),
            **UserSettings.model_validate(runtime.config["configurable"]).model_dump(
                mode="json"
            ),
        )
        await _start(
            self._runner,
            await get_thread_user(self._sessions, thread_id),
            turn,
            message,
        )
        now = _now()
        return _told(
            runtime,
            "Sent the follow-up.",
            {
                task_id: {
                    **seen,
                    "run_id": turn.run_id,
                    "status": await _started(self._runner, thread_id),
                    "last_updated_at": now,
                }
            },
        )

    async def _cancel(self, task_id: str, runtime: ToolRuntime) -> str | Command:
        """cancel_async_task, which waits a while for the task's run to end, with the
        report of a run that succeeded meanwhile"""
        found = await self._latest(task_id, runtime)
        if isinstance(found, str):
            return found
        task, run = found
        asked = task_status(run) in ("pending", "running")
        if asked:
            thread_id = UUID(task["thread_id"])
            await cancel_research_task(
                self._runner, thread_id, run.id, self._cancel_wait_s
            )
            [run] = await list_runs(
                self._sessions, [await self._runner.runtime.runs.get(run.id)]
            )
        status = task_status(run)
        if asked and status == "cancelled":
            answer = "Cancelled the task."
        elif status in ("pending", "running"):
            answer = "Asked the task to cancel. You are told when it ends."
        else:
            answer = _with_report(
                f"The task is {status}, so there is nothing to cancel.",
                status,
                run,
                self._settings.max_report_chars,
            )
        return _told(runtime, answer, {task_id: _seen(task, run)})

    async def _list(
        self,
        runtime: ToolRuntime,
        status_filter: Literal[
            "running", "pending", "waiting", "success", "error", "cancelled", "all"
        ]
        | None = None,
    ) -> str | Command:
        """list_async_tasks"""
        tasks = runtime.state.get("async_tasks") or {}
        latest = await self._runner.latest_runs(
            [UUID(task["thread_id"]) for task in tasks.values()]
        )
        seen = {
            task_id: _seen(task, latest[UUID(task["thread_id"])])
            for task_id, task in tasks.items()
        }
        shown = [
            task
            for task in seen.values()
            if status_filter in (None, "all") or task["status"] == status_filter
        ]
        if not shown:
            return _told(runtime, "No tasks.", seen)
        return _told(
            runtime,
            "\n".join(
                f"- task_id: {task['task_id']}  agent: {task['agent_name']}  "
                f"status: {task['status']}"
                for task in shown
            ),
            seen,
        )

    async def _pulled(self, state: AsyncSubAgentState) -> dict[str, Any] | None:
        """Records the tasks whose runs moved on, with a notification for each run
        that ended"""
        tasks = state.get("async_tasks") or {}
        moved = await moved_on(self._runner, tasks)
        if not moved:
            return None
        return {
            "async_tasks": {
                task_id: _seen(tasks[task_id], run) for task_id, run in moved.items()
            },
            "messages": [
                message
                for task_id, run in moved.items()
                if (
                    message := task_notification(
                        task_id, run, self._settings.max_report_chars
                    )
                )
                is not None
            ],
        }

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_agent(
        self, state: AsyncSubAgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Tells Zumi of the tasks whose runs ended since it last looked, and ends
        before the model a run that adds no message and whose last message isn't a
        human one, such as a wake with no news"""
        pulled = await self._pulled(state) or {}
        if pulled.get("messages") or isinstance(state["messages"][-1], HumanMessage):
            return pulled
        return {**pulled, "jump_to": "end"}

    @override
    async def abefore_model(
        self, state: AsyncSubAgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Tells Zumi of the tasks whose runs ended while it works"""
        return await self._pulled(state)
