import asyncio
import time
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import aclosing
from datetime import UTC, datetime
from uuid import UUID, uuid4

import anyio
import jsonpatch
import structlog
from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    SubagentFinishedEvent,
    SubagentStartedEvent,
    TextInputContent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    UserMessage,
)
from ag_ui_langgraph import CustomEventNames, LangGraphAgent
from anthropic import AnthropicError
from langchain_core.messages import AIMessage
from langgraph.graph.state import CompiledStateGraph
from openai import OpenAIError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.app.agui.served_agent import ServedAgent
from src.app.agui.usage import RunUsage
from src.clients.zumi_api import RunTokenAuth, ZumiApi
from src.infrastructure import review_failures, traced_run
from src.infrastructure.persistence import (
    RunEnd,
    RunErrorCode,
    RunLost,
    RunStatus,
    StaleRun,
    UnreadableRun,
    create_run_event,
    update_run_end,
)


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
    """The checkpoint's last AI message when it finished the turn, else the turn, after
    the latest step's node when the checkpoint holds the turn's user message"""
    history = [
        state
        async for state in graph.aget_state_history(
            {"configurable": {"thread_id": turn.thread_id}}, limit=2
        )
    ]
    messages = history[0].values.get("messages", []) if history else []
    if turn.run_id not in {message.id for message in messages}:
        return turn
    if not history[0].next:
        return next(
            (
                message
                for message in reversed(messages)
                if isinstance(message, AIMessage)
            ),
            AIMessage(""),
        )
    if len(history) < 2 or not history[1].next:
        return turn
    return turn.model_copy(update={"forwarded_props": {"nodeName": history[1].next[0]}})


class _SharedState:
    def __init__(self) -> None:
        """The agent's shared state as last saved and as the run's latest state event
        holds it"""
        self.saved: dict[str, object] = {}
        self.sent: dict[str, object] | None = None


async def _agent_events(
    served: ServedAgent,
    turn: RunAgentInput,
    user_id: UUID,
    usage: RunUsage,
    shared: _SharedState,
    resumed: bool,
    access_token: str | None,
    zumi_api: ZumiApi | None,
) -> AsyncIterator[BaseEvent]:
    """The turn's AG-UI events after RUN_STARTED, with the agent's shared state, first
    the saved one, as the thread's latest checkpoint holds it, when resumed or the
    thread's last run stopped partway, not at an interrupt, else once it differs from
    the saved one, as one snapshot then JSON Patch deltas,
    without other snapshots or the custom event that repeats a message sent whole,
    run_resumed first when resumed, ending in RUN_FINISHED or RUN_ERROR; keeps the
    saved shared state, as the run's state events update it, and the last sent one in
    shared; registers a new run first"""
    finished = False
    if resumed:
        yield CustomEvent(name="run_resumed", value=None)
    try:
        registered = (
            zumi_api is None
            or access_token is None
            or await zumi_api.register_run(turn.run_id, served.name, access_token)
        )
        async with served.open_graph(
            turn.run_id,
            None
            if zumi_api is None
            else RunTokenAuth(zumi_api, turn.run_id, user_id, registered),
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
                yield RunFinishedEvent(thread_id=turn.thread_id, run_id=turn.run_id)
                return
            agent = LangGraphAgent(
                name=served.name,
                graph=graph,
                config={**graph.config, "callbacks": [usage]},
                emit_raw_events=False,
                subagent_visibility="attributed",
            )
            async with aclosing(agent.run(goes_on)) as events:
                async for event in events:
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
                    finished = finished or event.type in (
                        EventType.RUN_FINISHED,
                        EventType.RUN_ERROR,
                    )
                    yield event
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
    def __init__(self, agent: str, provider: str, started_at: datetime) -> None:
        """Starts tallying what one run of agent, on provider, started at started_at,
        streams and uses"""
        self.agent = agent
        self.usage = RunUsage(agent, provider)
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
                "agentUsage": [
                    usage.model_dump(by_alias=True)
                    for usage in self.usage.model_usage()
                ],
                "toolUsage": [
                    usage.model_dump(by_alias=True) for usage in self.usage.tool_usage()
                ],
                "durationMs": self._ms_since_start(datetime.now(UTC)),
                "timeToFirstTokenMs": None
                if self._first_token_at is None
                else self._ms_since_start(self._first_token_at),
            }
            if isinstance(event, RunErrorEvent):
                update["code"] = (
                    RunErrorCode(event.code) if event.code else self.usage.error_code()
                )
        return agent, event.model_copy(update={**update, "metadata": metadata})

    @property
    def answer(self) -> str:
        """The run's last text message so far"""
        return self._texts.get(self._last_text_id, "")

    def end(self, event: RunFinishedEvent | RunErrorEvent) -> RunEnd:
        """How the run ends, as its stamped terminal event says"""
        failed = isinstance(event, RunErrorEvent)
        status = (
            RunStatus.error
            if failed
            else RunStatus.cancelled
            if isinstance(event.outcome, RunFinishedCancelledOutcome)
            else RunStatus.finished
        )
        return RunEnd(
            status=status,
            error_code=event.code if failed else None,
            error=event.message if failed else None,
            event=event,
            first_token_at=self._first_token_at,
            finished_at=datetime.now(UTC),
            answer=self.answer if status == RunStatus.finished else "",
            model_usage=self.usage.model_usage(),
            tool_usage=self.usage.tool_usage(),
        )


async def _end(
    connection: AsyncConnection,
    owner: str,
    run_id: str,
    tally: _RunTally,
    event: RunFinishedEvent | RunErrorEvent,
) -> bool:
    """Ends the run with event, stamped, while owner holds it, first sending the
    saved shared state again when the run failed or was cancelled after sending other
    state; logs whether it ended or another process has it, and says
    whether it ended"""
    shared = tally.shared
    try:
        if (
            shared.sent is not None
            and shared.sent != shared.saved
            and (
                isinstance(event, RunErrorEvent)
                or isinstance(event.outcome, RunFinishedCancelledOutcome)
            )
        ):
            await create_run_event(
                connection,
                run_id,
                owner,
                *tally.stamped(StateSnapshotEvent(snapshot=shared.saved)),
            )
    except RunLost:
        pass
    else:
        agent, stamped = tally.stamped(event)
        end = tally.end(stamped)
        if await update_run_end(connection, run_id, owner, agent, end):
            structlog.stdlib.get_logger().info(
                "run ended",
                agent=agent,
                run_id=run_id,
                status=end.status,
                error_code=end.error_code,
            )
            return True
    structlog.stdlib.get_logger().warning(
        "run lost to another process", agent=tally.agent, run_id=run_id
    )
    return False


def _cancelled(turn: RunAgentInput) -> RunFinishedEvent:
    """The RUN_FINISHED that ends the turn's run as cancelled"""
    return RunFinishedEvent(
        thread_id=turn.thread_id,
        run_id=turn.run_id,
        outcome=RunFinishedCancelledOutcome(),
    )


def run_started(agent: str, turn: RunAgentInput) -> RunStartedEvent:
    """The RUN_STARTED of the turn's run on the agent, stamped with its time and agent"""
    return RunStartedEvent(
        thread_id=turn.thread_id,
        run_id=turn.run_id,
        timestamp=round(time.time() * 1000),
        metadata={"agent": agent},
    )


def stale_end(
    run: StaleRun | UnreadableRun, max_attempts: int
) -> RunFinishedEvent | RunErrorEvent | None:
    """The event that ends a taken-over run at once, or None when it resumes"""
    if isinstance(run, UnreadableRun):
        return RunErrorEvent(message=run.error, code=RunErrorCode.storage_error)
    if run.cancel_requested:
        return _cancelled(run.input)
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
    engine: AsyncEngine,
    owner: str,
    served: ServedAgent,
    run: StaleRun | UnreadableRun,
    event: RunFinishedEvent | RunErrorEvent,
) -> bool:
    """Ends a run no process works on with event, while owner holds it, and says
    whether it ended"""
    async with engine.connect() as connection:
        return await _end(
            connection,
            owner,
            run.id,
            _RunTally(served.name, served.model_provider, run.created_at),
            event,
        )


async def _record(
    engine: AsyncEngine,
    owner: str,
    served: ServedAgent,
    turn: RunAgentInput,
    user_id: UUID,
    tally: _RunTally,
    resumed: bool,
    access_token: str | None,
    zumi_api: ZumiApi | None,
    cancels: Collection[str],
    ended: Callable[[], None],
) -> None:
    """Runs user_id's turn, recording each event while owner holds the run, then calls
    ended and ends it at the Zumi API; a cancel in cancels ends it as cancelled"""
    finished = False
    ended_here = False
    connection = await engine.connect()
    try:
        async with aclosing(
            _agent_events(
                served,
                turn,
                user_id,
                tally.usage,
                tally.shared,
                resumed,
                access_token,
                zumi_api,
            )
        ) as events:
            async for event in events:
                if isinstance(event, RunFinishedEvent | RunErrorEvent):
                    ended_here = await _end(
                        connection, owner, turn.run_id, tally, event
                    )
                    finished = True
                    ended()
                else:
                    agent, stamped = tally.stamped(event)
                    await create_run_event(
                        connection, turn.run_id, owner, agent, stamped
                    )
    except RunLost:
        structlog.stdlib.get_logger().warning(
            "run lost to another process", agent=served.name, run_id=turn.run_id
        )
    except asyncio.CancelledError:
        if finished or turn.run_id not in cancels:
            raise
        with anyio.CancelScope(shield=True):
            async with engine.connect() as ending:
                ended_here = await _end(
                    ending, owner, turn.run_id, tally, _cancelled(turn)
                )
    except Exception as error:
        if finished:
            raise
        async with engine.connect() as ending:
            ended_here = await _end(
                ending,
                owner,
                turn.run_id,
                tally,
                RunErrorEvent(
                    message=str(error.orig if isinstance(error, DBAPIError) else error)
                    or type(error).__name__,
                    code=RunErrorCode.storage_error,
                ),
            )
    finally:
        with anyio.CancelScope(shield=True):
            await connection.close()
            if ended_here and zumi_api is not None:
                await zumi_api.end_run(turn.run_id)


async def record_run(
    engine: AsyncEngine,
    owner: str,
    served: ServedAgent,
    turn: RunAgentInput,
    user_id: UUID,
    started_at: datetime,
    resumed: bool,
    access_token: str | None,
    zumi_api: ZumiApi | None,
    cancels: Collection[str],
    ended: Callable[[], None],
) -> None:
    """Runs user_id's turn as _record does, traced with the run's answer as the
    trace's output, as an eval run when its forwardedProps say source eval, else as a
    real run, whose trace goes to review when any of its feedback is false"""
    tally = _RunTally(served.name, served.model_provider, started_at)
    message = turn.messages[-1]
    props = turn.forwarded_props or {}
    source = "eval" if props.get("source") == "eval" else "real"
    with traced_run(
        served.name,
        str(user_id),
        turn.thread_id,
        turn.run_id,
        str(props.get("mode", "normal")),
        source,
        user_text(message) if isinstance(message, UserMessage) else "",
    ) as span:
        await _record(
            engine,
            owner,
            served,
            turn,
            user_id,
            tally,
            resumed,
            access_token,
            zumi_api,
            cancels,
            ended,
        )
        span.set_outputs(tally.answer)
    if source == "real":
        await asyncio.to_thread(review_failures, span.trace_id)
