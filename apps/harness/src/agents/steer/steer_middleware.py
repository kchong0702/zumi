from typing import Any, override

from ag_ui_langgraph.utils import agui_messages_to_langchain
from agent_runtime.langgraph import current_run
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.callbacks import adispatch_custom_event
from langgraph.runtime import Runtime

from src.features.runs.schemas import RunInputWrite

MESSAGES_STEERED = "messages_steered"
"""The name of the custom event that lists the queued runs whose messages joined the
run"""


class SteerMiddleware(AgentMiddleware):
    @override
    async def abefore_model(
        self, state: AgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Adds the messages queued to steer the run's thread to its conversation,
        oldest first, with those an earlier attempt took but didn't add, and tells the
        client which runs they were"""
        ctx = current_run()
        if ctx is None:
            return None
        added = {message.id for message in state["messages"]}
        taken = [
            steer
            for steer in (
                RunInputWrite.model_validate_json(run.input)
                for run in [*ctx.steered, *await ctx.take_steers()]
            )
            if not any(message.id in added for message in steer.turn.messages)
        ]
        if not taken:
            return None
        await adispatch_custom_event(
            MESSAGES_STEERED, {"runIds": [steer.turn.run_id for steer in taken]}
        )
        return {
            "messages": agui_messages_to_langchain(
                [message for steer in taken for message in steer.turn.messages]
            )
        }
