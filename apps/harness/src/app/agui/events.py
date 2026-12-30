import asyncio
import time
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
)
from contextlib import aclosing
from datetime import UTC, datetime
from typing import override
from uuid import UUID, uuid4

import anyio
import jsonpatch
import structlog
from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    EventType,
    Interrupt,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    SubagentFinishedEvent,
    SubagentStartedEvent,
    TextInputContent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallStartEvent,
    UserMessage,
)
from ag_ui_langgraph import CustomEventNames, LangGraphAgent
from ag_ui_langgraph.interrupts import lg_interrupts_to_agui
from anthropic import AnthropicError
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import START
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateUpdate
from openai import OpenAIError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.learner.quizzes import WRITE_QUIZ
from src.agents.sothoth.deep_research import PLAN_DISCARDED
from src.agents.steer import MESSAGES_STEERED
from src.app.actor import set_actor, user_actor
from src.app.agui.run_registry import RunRegistry
from src.app.agui.served_agent import ServedAgent
from src.app.agui.usage import RunUsage
from src.core.config import SpendSettings
from src.features.runs.constants import RUN_QUEUED
from src.features.runs.enums import Delivery, RunErrorCode, RunStatus
from src.features.runs.errors import RunLost
from src.features.runs.repository import create_run_event, update_run_end
from src.features.runs.schemas import LeasedRun, RunResult
from src.infrastructure import run_span, traced_run
from src.infrastructure.event_streams.run_event_stream import RunEventStream

NOT_FINISHED = (
    "This didn't finish: the user didn't say yes to it, or stopped it while it ran. "
    "Follow their latest message."
)
"""What Zumi hears of an action it asked for once the chat goes on without it"""

MESSAGE_UNREADABLE = "The saved message can't be read."
"""What a run whose saved turn can't be read ends with"""


def user_text(message: UserMessage) -> str:
    """The text of a user message, without its other content such as images"""
    if isinstance(message.content, str):
        return message.content
    return "".join(
        part.text for part in message.content if isinstance(part, TextInputContent)
    )


def _innermost(error: BaseException) -> BaseException:
    """The first error inside the exception groups wrapping error"""
    if isinstance(error, BaseExceptionGroup):
        return _innermost(error.exceptions[0])
    return error


async def _resumed(
    graph: CompiledStateGraph, turn: RunAgentInput
) -> RunAgentInput | AIMessage:
    """The last AI message the turn's run added when its checkpoint finished the turn,
    else the turn, after the latest step's node when the checkpoint already took the
    turn's input"""
    config: RunnableConfig = {"configurable": {"thread_id": turn.thread_id}}
    history = [state async for state in graph.aget_state_history(config, limit=2)]
    if (
        not history
        or (turn.resume and history[0].interrupts)
        or (history[0].metadata or {}).get("run_id") != turn.run_id
    ):
        return turn
    if not history[0].next:
        before: set[str | None] = set()
        state = history[0]
        while state.parent_config:
            state = await graph.aget_state(state.parent_config)
            if (state.metadata or {}).get("run_id") != turn.run_id:
                before = {message.id for message in state.values.get("messages", [])}
                break
        return next(
            (
                message
                for message in reversed(history[0].values.get("messages", []))
                if isinstance(message, AIMessage) and message.id not in before
            ),
            AIMessage(""),
        )
    if len(history) < 2 or not history[1].next:
        return turn
    return turn.model_copy(update={"forwarded_props": {"nodeName": history[1].next[0]}})


class _ResumingAgent(LangGraphAgent):
    @override
    def _build_command_from_agui_resume(
        self, entries: list, *, open_interrupts: list[Interrupt] | None = None
    ) -> Command:
        """Each answer by the interrupt it is for, since several may wait at once"""
        return Command(resume={entry.interrupt_id: entry.payload for entry in entries})


class _SharedState:
    def __init__(self) -> None:
        """The agent's shared state as last saved and as the run's latest state event
        holds it"""
        self.saved: dict[str, object] = {}
        self.sent: dict[str, object] | None = None


async def _turn_down(graph: CompiledStateGraph, thread_id: str) -> None:
    """Closes every unfinished call of a thread that stopped at an action and keeps
    what the finished ones did, without running again one allowed then stopped"""
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    state = await graph.aget_state(config)
    if not state.interrupts:
        return
    messages = state.values["messages"]
    asked = next(
        message for message in reversed(messages) if isinstance(message, AIMessage)
    )
    done = {
        message.tool_call_id for message in messages if isinstance(message, ToolMessage)
    }
    closed = [
        ToolMessage(
            NOT_FINISHED, name=call["name"], tool_call_id=call["id"], status="error"
        )
        for call in asked.tool_calls
        if call["id"] not in done
    ]
    await graph.abulk_update_state(
        config,
        [
            [
                StateUpdate(values, as_node="tools")
                for values in (
                    *(task.result for task in state.tasks if task.result),
                    {"messages": closed},
                )
            ]
        ],
    )


async def _agent_events(
    served: ServedAgent,
    turn: RunAgentInput,
    user_id: UUID,
    usage: RunUsage,
    shared: _SharedState,
    resumed: bool,
    registered: bool,
    registry: RunRegistry | None,
) -> AsyncIterator[BaseEvent]:
    """The turn's AG-UI events after RUN_STARTED, with the agent's shared state, first
    the saved one, as the thread's latest checkpoint holds it, when resumed or the
    thread's last run stopped partway, not at an interrupt, else once it differs from
    the saved one, as one snapshot then JSON Patch deltas, without other snapshots,
    the custom event that repeats a message sent whole or the arguments of
    write_quiz, which hold the quiz's answers, run_resumed first when resumed, ending
    in RUN_FINISHED or RUN_ERROR; keeps the saved shared state, as the run's state
    events update it, and the last sent one in shared"""
    finished = False
    if resumed:
        yield CustomEvent(name="run_resumed", value=None)
    try:
        async with served.open_graph(
            UUID(turn.run_id),
            None
            if registry is None
            else registry.run_tokens(UUID(turn.run_id), user_id, registered),
            user_id,
        ) as graph:
            thread = (
                await graph.aget_state({"configurable": {"thread_id": turn.thread_id}})
                if served.shared_state
                else None
            )
            shared.saved = {
                key: thread.values[saved]
                for key, saved in served.shared_state.items()
                if thread is not None and saved in thread.values
            }
            if thread is not None and (
                resumed or (thread.next and not thread.interrupts)
            ):
                shared.sent = shared.saved
                yield StateSnapshotEvent(snapshot=shared.saved)
            goes_on = await _resumed(graph, turn) if resumed else turn
            if isinstance(goes_on, AIMessage):
                message_id = goes_on.id or str(uuid4())
                subagent = None if goes_on.name == served.name else goes_on.name
                subagent_run_id = message_id if subagent else None
                if subagent:
                    yield SubagentStartedEvent(
                        subagent_run_id=message_id, name=subagent
                    )
                if goes_on.text:
                    yield TextMessageStartEvent(
                        message_id=message_id,
                        role="assistant",
                        subagent_run_id=subagent_run_id,
                    )
                    yield TextMessageContentEvent(
                        message_id=message_id,
                        delta=goes_on.text,
                        subagent_run_id=subagent_run_id,
                    )
                    yield TextMessageEndEvent(
                        message_id=message_id, subagent_run_id=subagent_run_id
                    )
                if subagent:
                    yield SubagentFinishedEvent(subagent_run_id=message_id)
                finished = True
                yield RunFinishedEvent(
                    thread_id=turn.thread_id,
                    run_id=turn.run_id,
                    outcome=RunFinishedCancelledOutcome()
                    if goes_on.additional_kwargs.get(PLAN_DISCARDED)
                    else None,
                )
                return
            if served.asks_approval and not turn.resume and goes_on is turn:
                await _turn_down(graph, turn.thread_id)
            if turn.resume and goes_on is turn:
                state = await graph.aget_state(
                    {"configurable": {"thread_id": turn.thread_id}}
                )
                waits = {entry.interrupt_id for entry in turn.resume} <= {
                    interrupt.id for interrupt in state.interrupts
                }
                if not waits and not resumed:
                    finished = True
                    yield RunErrorEvent(
                        message="The decision is on something that no longer waits.",
                        code=RunErrorCode.invalid_resume,
                    )
                    return
                refusal = (
                    await served.decision_refusal(user_id)
                    if waits
                    and served.decision_refusal is not None
                    and any(
                        not isinstance(entry.payload, dict)
                        or entry.payload.get("type") != "reject"
                        for entry in turn.resume
                    )
                    else None
                )
                if refusal is not None:
                    message_id = str(uuid4())
                    yield TextMessageStartEvent(message_id=message_id, role="assistant")
                    yield TextMessageContentEvent(message_id=message_id, delta=refusal)
                    yield TextMessageEndEvent(message_id=message_id)
                    finished = True
                    yield RunFinishedEvent(
                        thread_id=turn.thread_id,
                        run_id=turn.run_id,
                        result={"refused": RunErrorCode.daily_limit},
                        outcome=RunFinishedInterruptOutcome(
                            interrupts=lg_interrupts_to_agui(state.interrupts)
                        ),
                    )
                    return
            agent = _ResumingAgent(
                name=served.name,
                graph=graph,
                config={
                    **graph.config,
                    "callbacks": [usage],
                    "metadata": {
                        **graph.config.get("metadata", {}),
                        "run_id": turn.run_id,
                        "approval": (turn.forwarded_props or {}).get("approval"),
                    },
                },
                enable_legacy_on_interrupt_event=False,
                emit_interrupt_outcome=True,
                emit_raw_events=False,
                subagent_visibility="attributed",
            )
            quizzes: set[str] = set()
            discarded = False
            if goes_on is not turn:
                state = await graph.aget_state(
                    {"configurable": {"thread_id": turn.thread_id}}
                )
                last = state.values["messages"][-1]
                discarded = (
                    START not in state.next and PLAN_DISCARDED in last.additional_kwargs
                )
            async with aclosing(agent.run(goes_on)) as events:
                async for event in events:
                    if isinstance(event, CustomEvent) and event.name == PLAN_DISCARDED:
                        discarded = True
                    if discarded and isinstance(event, RunFinishedEvent):
                        event.outcome = RunFinishedCancelledOutcome()
                    if (
                        isinstance(event, ToolCallStartEvent)
                        and event.tool_call_name == WRITE_QUIZ
                    ):
                        quizzes.add(event.tool_call_id)
                    if (
                        isinstance(event, ToolCallArgsEvent)
                        and event.tool_call_id in quizzes
                    ):
                        continue
                    if isinstance(event, StateSnapshotEvent) and served.shared_state:
                        state = {
                            key: event.snapshot[key]
                            for key in served.shared_state
                            if key in event.snapshot
                        }
                        if shared.sent is None and state and state != shared.saved:
                            shared.sent = state
                            yield StateSnapshotEvent(snapshot=state)
                        elif shared.sent is not None and (
                            delta := jsonpatch.make_patch(shared.sent, state).patch
                        ):
                            shared.sent = state
                            yield StateDeltaEvent(delta=delta)
                        shared.saved = shared.saved | {
                            key: event.snapshot[saved]
                            for key, saved in served.shared_state.items()
                            if saved in event.snapshot
                        }
                        continue
                    if event.type in (
                        EventType.RUN_STARTED,
                        EventType.MESSAGES_SNAPSHOT,
                        EventType.STATE_SNAPSHOT,
                    ) or (
                        isinstance(event, CustomEvent)
                        and event.name
                        in (
                            CustomEventNames.ManuallyEmitMessage,
                            CustomEventNames.ManuallyEmitState,
                        )
                    ):
                        continue
                    if (
                        served.asks_approval
                        and isinstance(event, RunFinishedEvent)
                        and isinstance(event.outcome, RunFinishedInterruptOutcome)
                    ):
                        for interrupt in event.outcome.interrupts:
                            interrupt.reason = "tool_call"
                    finished = finished or event.type in (
                        EventType.RUN_FINISHED,
                        EventType.RUN_ERROR,
                    )
                    yield event
    except* GeneratorExit:
        pass
    except* Exception as errors:
        error = _innermost(errors)
        if finished:
            structlog.stdlib.get_logger().error(
                "the run failed after its terminal event",
                agent=served.name,
                run_id=turn.run_id,
                exc_info=error,
            )
        else:
            yield RunErrorEvent(
                message=str(error) or type(error).__name__,
                code=RunErrorCode.model_error
                if isinstance(error, OpenAIError | AnthropicError)
                else RunErrorCode.tool_error,
            )


class _RunTally:
    def __init__(
        self, served: ServedAgent, started_at: datetime, usage: RunUsage | None
    ) -> None:
        """Starts tallying what one run of the served agent, started at started_at,
        streams, with the usage its calls count in, none when no process works on it"""
        self.agent = served.name
        self._usage = usage
        self.shared = _SharedState()
        self._started_at = started_at
        self._first_token_at: datetime | None = None
        self._subagents: dict[str, str] = {}
        self._texts: dict[str, str] = {}
        self._last_text_id = ""

    def _ms_since_start(self, at: datetime) -> int:
        """Milliseconds from the run's start to at"""
        return round((at - self._started_at).total_seconds() * 1000)

    def _agent(self, event: BaseEvent) -> str:
        """The agent that produced event: the subagent ag-ui-langgraph attributes it
        to, or the served agent"""
        if isinstance(event, SubagentStartedEvent):
            self._subagents[event.subagent_run_id] = event.name
        subagent_run_id = getattr(event, "subagent_run_id", None)
        if subagent_run_id is None:
            return self.agent
        return self._subagents.get(subagent_run_id, self.agent)

    def stamped(self, event: BaseEvent) -> tuple[str, BaseEvent]:
        """The agent that produced event, and event stamped with its time and agent;
        a terminal event also gets the usage by agent and tool, timings and a code"""
        agent = self._agent(event)
        if isinstance(event, TextMessageContentEvent):
            self._first_token_at = self._first_token_at or datetime.now(UTC)
            self._texts[event.message_id] = (
                self._texts.get(event.message_id, "") + event.delta
            )
            self._last_text_id = event.message_id
        metadata = {**(event.metadata or {}), "agent": agent}
        update: dict[str, object] = {"timestamp": round(time.time() * 1000)}
        if isinstance(event, RunFinishedEvent | RunErrorEvent):
            metadata |= {
                "agentUsage": self._usage.agent_usage() if self._usage else [],
                "toolUsage": self._usage.tool_usage() if self._usage else [],
                "durationMs": self._ms_since_start(datetime.now(UTC)),
                "timeToFirstTokenMs": None
                if self._first_token_at is None
                else self._ms_since_start(self._first_token_at),
            }
            if isinstance(event, RunErrorEvent) and not event.code and self._usage:
                update["code"] = self._usage.error_code()
        return agent, event.model_copy(update={**update, "metadata": metadata})

    @property
    def answer(self) -> str:
        """The run's last text message so far"""
        return self._texts.get(self._last_text_id, "")

    def result(self, event: RunFinishedEvent | RunErrorEvent) -> RunResult:
        """How the run ends, as its stamped terminal event says"""
        failed = isinstance(event, RunErrorEvent)
        status = (
            RunStatus.interrupted
            if failed and event.code == RunErrorCode.invalid_resume
            else RunStatus.error
            if failed
            else RunStatus.cancelled
            if isinstance(event.outcome, RunFinishedCancelledOutcome)
            else RunStatus.interrupted
            if isinstance(event.outcome, RunFinishedInterruptOutcome)
            else RunStatus.finished
        )
        refused = None if failed else (event.result or {}).get("refused")
        return RunResult(
            status=status,
            error_code=event.code if failed else refused,
            error=event.message if failed else None,
            event=event,
            first_token_at=self._first_token_at,
            finished_at=datetime.now(UTC),
            answer=self.answer if refused or status == RunStatus.finished else "",
        )


async def _end(
    session: AsyncSession,
    event_stream: RunEventStream,
    owner: str | None,
    run_id: UUID,
    tally: _RunTally,
    event: RunFinishedEvent | RunErrorEvent,
    on_end: Callable[[AsyncSession, UUID], Awaitable[None]],
) -> LeasedRun | None:
    """Ends the run with event, stamped, while owner holds it or, with no owner, while
    it is registering, pending or queued, first sending the saved shared state again
    when a process held the run and it failed or was cancelled after sending other
    state; logs whether it ended or another process has it, and says how the run it
    ended stood, or None when it ended none"""
    shared = tally.shared
    try:
        if (
            owner is not None
            and shared.sent is not None
            and shared.sent != shared.saved
            and (
                isinstance(event, RunErrorEvent)
                or isinstance(event.outcome, RunFinishedCancelledOutcome)
            )
        ):
            await create_run_event(
                session,
                event_stream,
                run_id,
                owner,
                *tally.stamped(StateSnapshotEvent(snapshot=shared.saved)),
            )
    except RunLost:
        pass
    else:
        agent, stamped = tally.stamped(event)
        result = tally.result(stamped)
        ended = await update_run_end(
            session, event_stream, run_id, owner, agent, result, on_end
        )
        if ended is not None:
            structlog.stdlib.get_logger().info(
                "run ended",
                agent=agent,
                run_id=str(run_id),
                status=result.status,
                error_code=result.error_code,
            )
            return ended
    if owner is not None:
        structlog.stdlib.get_logger().warning(
            "run lost to another process", agent=tally.agent, run_id=str(run_id)
        )
    return None


def cancelled(thread_id: str, run_id: UUID) -> RunFinishedEvent:
    """The RUN_FINISHED that ends the run on the thread as cancelled"""
    return RunFinishedEvent(
        thread_id=thread_id, run_id=str(run_id), outcome=RunFinishedCancelledOutcome()
    )


def run_started(agent: str, turn: RunAgentInput) -> RunStartedEvent:
    """The RUN_STARTED of the turn's run on the agent, stamped with its time and agent"""
    return RunStartedEvent(
        thread_id=turn.thread_id,
        run_id=turn.run_id,
        timestamp=round(time.time() * 1000),
        metadata={"agent": agent},
    )


def run_queued(agent: str, delivery: Delivery) -> CustomEvent:
    """The run_queued event of a run on the agent queued behind its thread's active
    run for delivery, stamped with its time and agent"""
    return CustomEvent(
        name=RUN_QUEUED,
        value={"delivery": delivery},
        timestamp=round(time.time() * 1000),
        metadata={"agent": agent},
    )


def stale_end(
    run: LeasedRun, max_attempts: int
) -> RunFinishedEvent | RunErrorEvent | None:
    """The event that ends a taken-over run at once, or None when it resumes"""
    if run.input is None:
        return RunErrorEvent(
            message=MESSAGE_UNREADABLE, code=RunErrorCode.storage_error
        )
    if run.cancel_requested:
        return cancelled(run.input.thread_id, run.id)
    if not run.resumable:
        return RunErrorEvent(
            message="The assistant stopped responding.", code=RunErrorCode.timeout
        )
    if run.attempts > max_attempts:
        return RunErrorEvent(
            message="The assistant kept stopping on this message.",
            code=RunErrorCode.timeout,
        )
    return None


async def end_run(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    owner: str | None,
    served: ServedAgent,
    run_id: UUID,
    started_at: datetime,
    event: RunFinishedEvent | RunErrorEvent,
    on_end: Callable[[AsyncSession, UUID], Awaitable[None]],
) -> LeasedRun | None:
    """Ends a run no process works on with event, while owner holds it, or while it
    is registering, pending or queued with no owner; says how the run it ended stood,
    or None when it ended none"""
    async with sessions() as session:
        return await _end(
            session,
            event_stream,
            owner,
            run_id,
            _RunTally(served, started_at, None),
            event,
            on_end,
        )


async def _record(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    owner: str,
    served: ServedAgent,
    turn: RunAgentInput,
    user_id: UUID,
    usage: RunUsage,
    tally: _RunTally,
    resumed: bool,
    registered: bool,
    registry: RunRegistry | None,
    cancels: Collection[UUID],
    ended: Callable[[], None],
    spawn: Callable[[Coroutine[None, None, None]], None],
    on_end: Callable[[AsyncSession, UUID], Awaitable[None]],
) -> None:
    """Runs user_id's turn, recording each event while owner holds the run, then calls
    ended and ends it at the registry; a cancel in cancels ends it as cancelled. A run
    the registry didn't register, such as one the harness started, gets no run tokens
    and isn't ended there. The queued runs whose messages joined it, which the registry
    registered when they were queued, are ended there in work spawn starts"""
    run_id = UUID(turn.run_id)
    finished = False
    ended_here = False
    steered: list[UUID] = []
    session = sessions()
    try:
        async with aclosing(
            _agent_events(
                served,
                turn,
                user_id,
                usage,
                tally.shared,
                resumed,
                registered,
                registry,
            )
        ) as events:
            async for event in events:
                if isinstance(event, RunFinishedEvent | RunErrorEvent):
                    ended_here = (
                        await _end(
                            session,
                            event_stream,
                            owner,
                            run_id,
                            tally,
                            event,
                            on_end,
                        )
                        is not None
                    )
                    finished = True
                    ended()
                else:
                    if (
                        isinstance(event, CustomEvent)
                        and event.name == MESSAGES_STEERED
                    ):
                        steered.extend(UUID(steer) for steer in event.value["runIds"])
                    agent, stamped = tally.stamped(event)
                    await create_run_event(
                        session, event_stream, run_id, owner, agent, stamped
                    )
    except RunLost:
        structlog.stdlib.get_logger().warning(
            "run lost to another process", agent=served.name, run_id=str(run_id)
        )
    except asyncio.CancelledError:
        if finished or run_id not in cancels:
            raise
        with anyio.CancelScope(shield=True):
            async with sessions() as ending:
                ended_here = (
                    await _end(
                        ending,
                        event_stream,
                        owner,
                        run_id,
                        tally,
                        cancelled(turn.thread_id, run_id),
                        on_end,
                    )
                    is not None
                )
    except Exception as error:
        if finished:
            raise
        async with sessions() as ending:
            ended_here = (
                await _end(
                    ending,
                    event_stream,
                    owner,
                    run_id,
                    tally,
                    RunErrorEvent(
                        message=str(
                            error.orig if isinstance(error, DBAPIError) else error
                        )
                        or type(error).__name__,
                        code=RunErrorCode.storage_error,
                    ),
                    on_end,
                )
                is not None
            )
    finally:
        with anyio.CancelScope(shield=True):
            await session.close()
            await usage.saved()
            if ended_here and registered and registry is not None:
                await registry.end_run(run_id)
            if registry is not None:
                for steer in steered:
                    spawn(registry.end_run(steer))


async def record_run(
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    owner: str,
    served: ServedAgent,
    turn: RunAgentInput,
    user_id: UUID,
    started_at: datetime,
    resumed: bool,
    registered: bool,
    registry: RunRegistry | None,
    cancels: Collection[UUID],
    ended: Callable[[], None],
    spawn: Callable[[Coroutine[None, None, None]], None],
    on_end: Callable[[AsyncSession, UUID], Awaitable[None]],
    traceparent: str | None,
    spend: SpendSettings,
) -> None:
    """Runs user_id's turn as _record does, in traceparent's trace, and traced in MLflow
    with its answer, as an eval run when its forwardedProps say so, else a real one"""
    set_actor(user_actor(user_id))
    run_id = UUID(turn.run_id)
    usage = RunUsage(
        served.name,
        served.model_provider,
        spend,
        sessions,
        user_id,
        run_id,
    )
    tally = _RunTally(served, started_at, usage)
    props = turn.forwarded_props or {}
    source = "eval" if props.get("source") == "eval" else "real"
    with (
        run_span(served.name, run_id, traceparent),
        traced_run(
            served.name,
            str(user_id),
            turn.thread_id,
            run_id,
            str(props.get("mode", "normal")),
            source,
            user_text(turn.messages[-1])
            if turn.messages and isinstance(turn.messages[-1], UserMessage)
            else "",
        ) as span,
    ):
        await _record(
            sessions,
            event_stream,
            owner,
            served,
            turn,
            user_id,
            usage,
            tally,
            resumed,
            registered,
            registry,
            cancels,
            ended,
            spawn,
            on_end,
        )
        span.set_outputs(tally.answer)
