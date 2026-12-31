from collections.abc import Callable, Sequence
from typing import Any, override

from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AnyMessage
from langgraph.runtime import Runtime

from agent_runtime.langgraph.graph import current_run

MESSAGES_STEERED = "messages_steered"
"""The name of the custom event that lists the steer runs whose messages joined the
run"""


class SteerMiddleware(AgentMiddleware):
    def __init__(self, read_messages: Callable[[bytes], Sequence[AnyMessage]]) -> None:
        """Adds the messages of the steer runs queued on the run's thread, read from
        each one's input with read_messages"""
        super().__init__()
        self._read_messages = read_messages

    @override
    async def abefore_model(
        self, state: AgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Adds the messages queued to steer the run, those an earlier attempt took
        included, and tells the client which runs they were"""
        ctx = current_run()
        if ctx is None:
            return None

        added = {message.id for message in state["messages"]}
        read = {
            run.run_id: self._read_messages(run.input)
            for run in [*ctx.steered, *await ctx.take_steers()]
        }
        taken = {
            run_id: messages
            for run_id, messages in read.items()
            if not any(message.id in added for message in messages)
        }
        if not taken:
            return None

        await adispatch_custom_event(
            MESSAGES_STEERED, {"runIds": [str(run_id) for run_id in taken]}
        )
        return {
            "messages": [message for messages in taken.values() for message in messages]
        }
