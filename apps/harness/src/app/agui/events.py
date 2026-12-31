import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Any, override
from uuid import UUID, uuid4

import jsonpatch
import structlog
from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    DocumentPart,
    EventType,
    FileSource,
    ImagePart,
    Interrupt,
    Message,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    StateDeltaEvent,
    StateSnapshotEvent,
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
from ag_ui_langgraph.agent import PreparedStream
from ag_ui_langgraph.types import State
from ag_ui_langgraph.utils import agui_messages_to_langchain
from anthropic import AnthropicError
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    MessageLikeRepresentation,
    ToolMessage,
    add_notification_metadata,
    convert_to_messages,
)
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot, StateUpdate
from openai import OpenAIError

from src.app.agui.executable import Executable
from src.app.agui.run_registry import RunRegistry
from src.app.agui.usage import RunUsage
from src.db.engine import BRIEF_DATABASE_ERRORS
from src.features.quizzes.quizzes import WRITE_QUIZ
from src.features.runs.constants import SCHEDULE
from src.features.runs.enums import RunErrorCode
from src.features.runs.schemas import RunInputWrite, UserSettings

NOT_FINISHED = (
    "This didn't finish: the user didn't say yes to it, or stopped it while it ran. "
    "Follow their latest message."
)
"""What Zumi hears of an action it asked for once the chat goes on without it"""


def _user_content(message: UserMessage) -> str | list[str | dict]:
    """A user message's content as LangChain's: its text, a picture as a line naming
    it and an image block, and a file as a line naming it"""
    if isinstance(message.content, str):
        return message.content
    content: list[str | dict] = []
    for part in message.content:
        if isinstance(part, TextInputContent):
            content.append({"type": "text", "text": part.text})
        elif isinstance(part, ImagePart) and isinstance(part.source, FileSource):
            content += [
                {
                    "type": "text",
                    "text": f"\n\nThe user attached the picture "
                    f"{part.metadata['filename']} as asset:{part.source.value}.",
                },
                {
                    "type": "image",
                    "file_id": part.source.value,
                    "mime_type": part.source.mime_type,
                    "extras": {"filename": part.metadata["filename"]},
                },
            ]
        elif isinstance(part, DocumentPart) and isinstance(part.source, FileSource):
            content.append(
                {
                    "type": "text",
                    "text": f"\n\nThe user attached the file "
                    f"{part.metadata['filename']}; read it with "
                    f'fetch_source("asset:{part.source.value}").',
                }
            )
    return content


def _with_user_content(
    messages: list[BaseMessage], sent: list[Message]
) -> list[BaseMessage]:
    """messages, converted from sent, with each user message's pictures and files"""
    contents = {
        message.id: _user_content(message)
        for message in sent
        if isinstance(message, UserMessage)
    }
    return [
        message.model_copy(update={"content": contents[message.id]})
        if isinstance(message, HumanMessage) and message.id in contents
        else message
        for message in messages
    ]


def steered_messages(input: bytes) -> list[BaseMessage]:
    """The messages of a steer run, read from its stored input"""
    sent = RunInputWrite.model_validate_json(input).turn.messages
    return _with_user_content(agui_messages_to_langchain(sent), sent)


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


def _as_update(output: Any) -> Any:
    """output, or when it holds Commands, as a node returns them, their updates of
    this graph's state merged in order, with every message they add"""
    outputs = output if isinstance(output, list) else [output]
    if not any(isinstance(item, Command) for item in outputs):
        return output
    merged: dict[str, Any] = {"messages": []}
    for item in outputs:
        update = (
            item.update
            if isinstance(item, Command) and item.graph is None
            else item
            if isinstance(item, dict)
            else {}
        )
        if not isinstance(update, dict):
            continue
        added = update.get("messages", [])
        merged |= {
            **update,
            "messages": [
                *merged["messages"],
                *(added if isinstance(added, list) else [added]),
            ],
        }
    return merged


async def _with_updates(events: AsyncIterator[Any]) -> AsyncIterator[Any]:
    """events, with each node's Commands at its end as the state update they make"""
    async with aclosing(events) as stream:
        async for event in stream:
            output = event["data"].get("output")
            update = _as_update(output)
            yield (
                event
                if event["event"] != "on_chain_end" or update is output
                else {**event, "data": {**event["data"], "output": update}}
            )


class _ResumingAgent(LangGraphAgent):
    @override
    async def prepare_stream(
        self, input: RunAgentInput, agent_state: State, config: RunnableConfig
    ) -> PreparedStream:
        """The adapter's stream, with nodes' Commands read as state updates"""
        prepared = await super().prepare_stream(input, agent_state, config)
        if prepared["stream"] is None:
            return prepared
        return {**prepared, "stream": _with_updates(prepared["stream"])}

    @override
    def langgraph_default_merge_state(
        self, state: State, messages: list[BaseMessage], input: RunAgentInput
    ) -> State:
        """Merges the turn's messages with their pictures and files, a due job's marked,
        then a wake's task notification, and has the agent load its skills again"""
        messages = _with_user_content(messages, input.messages)
        if (input.forwarded_props or {}).get("source") == SCHEDULE:
            messages = [
                add_notification_metadata(message, source=SCHEDULE)
                if isinstance(message, HumanMessage)
                else message
                for message in messages
            ]
        if notification := (input.forwarded_props or {}).get("task_notification"):
            messages = [*messages, *convert_to_messages([notification])]
        return {
            **super().langgraph_default_merge_state(state, messages, input),
            "skills_metadata": None,
        }

    @override
    def _build_command_from_agui_resume(
        self, entries: list, *, open_interrupts: list[Interrupt] | None = None
    ) -> Command:
        """Each answer by the interrupt it is for, since several may wait at once"""
        return Command(resume={entry.interrupt_id: entry.payload for entry in entries})


class SharedState:
    def __init__(self) -> None:
        """The agent's shared state as last saved and as the run's latest state event
        holds it"""
        self.saved: dict[str, object] = {}
        self.sent: dict[str, object] | None = None


def _stopped(state: StateSnapshot) -> StateSnapshot:
    """The innermost state of state's subgraphs that stopped at an action"""
    return next(
        (
            _stopped(task.state)
            for task in state.tasks
            if isinstance(task.state, StateSnapshot) and task.state.interrupts
        ),
        state,
    )


async def _turn_down(graph: CompiledStateGraph, config: RunnableConfig) -> None:
    """Closes every unfinished call of a thread stopped at an action, keeping the
    finished ones, in a checkpoint of no run, so LangGraph takes the turn's input"""
    outer = await graph.aget_state(config, subgraphs=True)
    if not outer.interrupts:
        return
    state = _stopped(outer)
    messages = state.values["messages"]
    asked = next(
        message for message in reversed(messages) if isinstance(message, AIMessage)
    )
    finished = [
        message
        for task in state.tasks
        if task.result
        for message in task.result.get("messages", [])
    ]
    done = {
        message.tool_call_id
        for message in [*messages, *finished]
        if isinstance(message, ToolMessage)
    }
    closed = [
        ToolMessage(
            NOT_FINISHED, name=call["name"], tool_call_id=call["id"], status="error"
        )
        for call in asked.tool_calls
        if call["id"] not in done
    ]
    await graph.abulk_update_state(
        {
            **config,
            "configurable": {
                **config.get("configurable", {}),
                "checkpoint_ns": state.config["configurable"]["checkpoint_ns"],
            },
            "metadata": {"run_id": ""},
        },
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
    for task in outer.tasks:
        if isinstance(task.state, StateSnapshot) and task.state.interrupts:
            await graph.abulk_update_state(
                {**config, "metadata": {"run_id": ""}},
                [
                    [
                        StateUpdate(
                            {"messages": [*messages, *finished, *closed]},
                            as_node=task.name,
                        )
                    ]
                ],
            )


async def agent_events(
    served: Executable,
    turn: RunAgentInput,
    user_id: UUID,
    usage: RunUsage,
    shared: SharedState,
    resumed: bool,
    registered: bool,
    registry: RunRegistry | None,
    config: RunnableConfig,
    news: Callable[[Mapping[str, Any]], Awaitable[MessageLikeRepresentation | None]]
    | None = None,
) -> AsyncIterator[BaseEvent]:
    """The turn's AG-UI events after RUN_STARTED with its shared state, ending in
    RUN_FINISHED or RUN_ERROR; with news, a wake runs on the news it finds"""
    finished = False
    settings = UserSettings.model_validate(turn.forwarded_props or {})
    if resumed:
        yield CustomEvent(name="run_resumed", value=None)
    try:
        async with served.open_graph(
            UUID(turn.run_id),
            None
            if registry is None
            else registry.run_tokens(UUID(turn.run_id), user_id, registered),
            user_id,
            settings.capabilities_off,
        ) as graph:
            if news is not None:
                notification = await news((await graph.aget_state(config)).values)
                if notification is None:
                    finished = True
                    yield RunFinishedEvent(thread_id=turn.thread_id, run_id=turn.run_id)
                    return
                turn = turn.model_copy(
                    update={
                        "forwarded_props": {
                            **(turn.forwarded_props or {}),
                            "task_notification": notification,
                        }
                    }
                )
            thread = await graph.aget_state(config) if served.shared_state else None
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
                if goes_on.text:
                    yield TextMessageStartEvent(message_id=message_id, role="assistant")
                    yield TextMessageContentEvent(
                        message_id=message_id, delta=goes_on.text
                    )
                    yield TextMessageEndEvent(message_id=message_id)
                finished = True
                yield RunFinishedEvent(thread_id=turn.thread_id, run_id=turn.run_id)
                return
            if not turn.resume and goes_on is turn:
                await _turn_down(graph, config)
            if turn.resume and goes_on is turn:
                state = await graph.aget_state(config)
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
            agent = _ResumingAgent(
                name=served.name,
                graph=graph,
                config={
                    **graph.config,
                    "configurable": {
                        **graph.config.get("configurable", {}),
                        **config["configurable"],
                        "force_tool": (turn.forwarded_props or {}).get("force_tool"),
                        **settings.model_dump(),
                    },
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
            async with aclosing(agent.run(goes_on)) as events:
                async for event in events:
                    if isinstance(event, RunErrorEvent) and isinstance(
                        usage.error, BRIEF_DATABASE_ERRORS
                    ):
                        raise usage.error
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
                    if isinstance(event, RunFinishedEvent) and isinstance(
                        event.outcome, RunFinishedInterruptOutcome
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
        elif isinstance(error, BRIEF_DATABASE_ERRORS):
            raise error
        else:
            yield RunErrorEvent(
                message=str(error) or type(error).__name__,
                code=RunErrorCode.model_error
                if isinstance(error, OpenAIError | AnthropicError)
                else RunErrorCode.tool_error,
            )


class RunTally:
    def __init__(
        self, served: Executable, started_at: datetime, usage: RunUsage
    ) -> None:
        """Starts tallying what one run of the served agent, started at started_at,
        streams, with the usage its calls count in"""
        self.agent = served.name
        self._usage = usage
        self.shared = SharedState()
        self._started_at = started_at
        self.first_token_at: datetime | None = None
        """When the run streamed its first text"""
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

    def stamped[E: BaseEvent](self, event: E) -> E:
        """The event stamped with its time and the agent that produced it; a terminal
        event also gets the usage by agent and tool, timings and a code"""
        agent = self._agent(event)
        if isinstance(event, TextMessageContentEvent):
            self.first_token_at = self.first_token_at or datetime.now(UTC)
            self._texts[event.message_id] = (
                self._texts.get(event.message_id, "") + event.delta
            )
            self._last_text_id = event.message_id
        metadata = {**(event.metadata or {}), "agent": agent}
        update: dict[str, object] = {"timestamp": round(time.time() * 1000)}
        if isinstance(event, RunFinishedEvent | RunErrorEvent):
            metadata |= {
                "agentUsage": self._usage.agent_usage(),
                "toolUsage": self._usage.tool_usage(),
                "durationMs": self._ms_since_start(datetime.now(UTC)),
                "timeToFirstTokenMs": None
                if self.first_token_at is None
                else self._ms_since_start(self.first_token_at),
            }
            if isinstance(event, RunErrorEvent) and not event.code:
                update["code"] = self._usage.error_code()
        return event.model_copy(update={**update, "metadata": metadata})

    @property
    def answer(self) -> str:
        """The run's last text message so far"""
        return self._texts.get(self._last_text_id, "")
