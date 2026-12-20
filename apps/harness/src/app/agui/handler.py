import asyncio
from contextlib import aclosing
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from ag_ui.core import (
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    StateSnapshotEvent,
    UserMessage,
)
from agent_runtime import RunContext, RunFailed, RunHandler, RunInterrupted
from agent_runtime.langgraph import graph_config
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.actor import set_actor, user_actor
from src.app.agui.events import RunTally, agent_events, user_text
from src.app.agui.executable import Executable
from src.app.agui.run_registry import RunRegistry
from src.app.agui.usage import RunUsage
from src.core.config import SpendSettings
from src.core.runners.runner import Runner
from src.db.engine import BRIEF_DATABASE_ERRORS
from src.features.runs.constants import (
    HARNESS_CLIENT,
    REFUSED_DECISION_CODES,
    WAKE_CLIENT,
)
from src.features.runs.enums import RunErrorCode
from src.features.runs.repository import update_run_answer
from src.features.runs.schemas import RunInputWrite
from src.features.tasks.service import TaskService
from src.infrastructure import traced_run

TOOLS_UNAVAILABLE = (
    "Zumi can't reach its tools right now, so it couldn't answer this message. "
    "Please try again."
)
"""What a user's run the registry didn't register ends with"""


def _refused(terminal: RunFinishedEvent | RunErrorEvent) -> bool:
    """Whether the terminal event ends a run whose decision was refused, so what it was
    on still waits"""
    if isinstance(terminal, RunErrorEvent):
        return terminal.code in REFUSED_DECISION_CODES
    return (terminal.result or {}).get("refused") in REFUSED_DECISION_CODES


def _answered(terminal: RunFinishedEvent | RunErrorEvent | None) -> bool:
    """Whether the run ending with terminal, none when it was cancelled, answered: it
    finished, or its decision was refused with a reply"""
    return isinstance(terminal, RunFinishedEvent) and (
        terminal.outcome is None or _refused(terminal)
    )


async def _terminal(
    served: Executable,
    registry: RunRegistry | None,
    tasks: TaskService,
    run: RunInputWrite,
    usage: RunUsage,
    tally: RunTally,
    ctx: RunContext,
) -> RunFinishedEvent | RunErrorEvent:
    """Sends the run's AG-UI events, stamped, and returns its terminal event, after the
    saved shared state again when it failed or was cancelled after sending other state"""
    if (
        run.client_id not in (HARNESS_CLIENT, WAKE_CLIENT)
        and registry is not None
        and not run.registered
    ):
        return RunErrorEvent(
            message=TOOLS_UNAVAILABLE, code=RunErrorCode.tools_unavailable
        )
    shared = tally.shared
    terminal: RunFinishedEvent | RunErrorEvent | None = None
    try:
        async with aclosing(
            agent_events(
                served,
                run.turn,
                run.user_id,
                usage,
                shared,
                ctx.resuming,
                run.registered,
                registry,
                graph_config(ctx),
                partial(
                    tasks.news,
                    run.user_id,
                    UUID((run.turn.forwarded_props or {})["woken_task"]),
                    UUID(run.turn.run_id),
                )
                if run.client_id == WAKE_CLIENT
                else None,
            )
        ) as events:
            async for event in events:
                if isinstance(event, RunFinishedEvent | RunErrorEvent):
                    terminal = event
                    return terminal
                stamped = tally.stamped(event)
                await ctx.emit(
                    stamped.type, stamped.model_dump_json(by_alias=True).encode()
                )
    finally:
        if (
            shared.sent is not None
            and shared.sent != shared.saved
            and (
                terminal is None
                or isinstance(terminal, RunErrorEvent)
                or isinstance(terminal.outcome, RunFinishedCancelledOutcome)
            )
        ):
            snapshot = tally.stamped(StateSnapshotEvent(snapshot=shared.saved))
            await asyncio.shield(
                ctx.emit(
                    snapshot.type, snapshot.model_dump_json(by_alias=True).encode()
                )
            )
    raise RuntimeError("the agent's events ended without a terminal event")


async def _run(
    served: Executable,
    runner: Runner,
    sessions: async_sessionmaker[AsyncSession],
    registry: RunRegistry | None,
    spend: SpendSettings,
    tasks: TaskService,
    ctx: RunContext,
) -> bytes:
    """Runs the leased run's turn on the served agent and returns its stamped terminal
    event: an interrupt or a refused decision ends it interrupted, an error as failed"""
    run = RunInputWrite.model_validate_json(ctx.input)
    set_actor(user_actor(run.user_id))
    await runner.save_run(run)
    usage = RunUsage(
        served.name,
        served.model_provider,
        spend,
        sessions,
        run.user_id,
        ctx.run.run_id,
    )
    tally = RunTally(served, ctx.run.started_at or datetime.now(UTC), usage)
    props = run.turn.forwarded_props or {}
    with traced_run(
        served.name,
        str(run.user_id),
        run.turn.thread_id,
        ctx.run.run_id,
        str(props.get("mode", "normal")),
        "eval" if props.get("source") == "eval" else "real",
        user_text(run.turn.messages[-1])
        if run.turn.messages and isinstance(run.turn.messages[-1], UserMessage)
        else "",
    ) as span:
        terminal: RunFinishedEvent | RunErrorEvent | None = None
        try:
            terminal = tally.stamped(
                await _terminal(served, registry, run, usage, tally, ctx)
            )
        finally:
            await asyncio.shield(usage.saved())
            await asyncio.shield(
                update_run_answer(
                    sessions,
                    ctx.run.run_id,
                    tally.first_token_at,
                    tally.answer if _answered(terminal) else "",
                )
            )
        span.set_outputs(tally.answer)
    result = terminal.model_dump_json(by_alias=True).encode()
    if _refused(terminal) or (
        isinstance(terminal, RunFinishedEvent)
        and isinstance(terminal.outcome, RunFinishedInterruptOutcome)
    ):
        raise RunInterrupted(result=result)
    if isinstance(terminal, RunErrorEvent):
        raise RunFailed(
            terminal.code or RunErrorCode.tool_error, terminal.message, result=result
        )
    return result


def graph_handler(
    served: Executable,
    runner: Runner,
    sessions: async_sessionmaker[AsyncSession],
    registry: RunRegistry | None,
    spend: SpendSettings,
    tasks: TaskService,
) -> RunHandler:
    """The handler that runs the served agent's runs and puts a run back in the queue
    after a brief database error"""
    return RunHandler(
        partial(_run, served, runner, sessions, registry, spend, tasks),
        retry_on=BRIEF_DATABASE_ERRORS,
    )
