from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from string import Template
from typing import Annotated, Any, NotRequired, override
from uuid import UUID

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
)
from langchain.agents.middleware.types import PrivateStateAttr
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from z0_guardrail import untrusted

from src.agents.middlewares.memory_store import MemoryStore
from src.agents.prompt import read_prompt


class MemoryRecallState(AgentState):
    memories: NotRequired[Annotated[list[str], PrivateStateAttr]]
    """The user's memories recalled for the turn's message"""


@cache
def _recall_prompt() -> Template:
    """What the model is told about the memories recalled for the turn"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/memory_recall_middleware.md")
    )


class MemoryRecallMiddleware(AgentMiddleware[MemoryRecallState]):
    state_schema = MemoryRecallState

    def __init__(self, store: MemoryStore, user_id: UUID) -> None:
        """Gives the model the user's memories that match the turn's message, marked
        untrusted"""
        super().__init__()
        self._store = store
        self._user_id = user_id

    @override
    async def abefore_agent(
        self, state: MemoryRecallState, runtime: Runtime
    ) -> dict[str, Any]:
        """Recalls the user's memories that match the turn's message"""
        message = next(
            message
            for message in reversed(state["messages"])
            if isinstance(message, HumanMessage)
        )
        return {"memories": await self._store.recall(self._user_id, message.text)}

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Adds the turn's recalled memories to the system prompt inside <memory
        untrusted>"""
        memories = request.state.get("memories")
        if not memories:
            return await handler(request)
        recalled = _recall_prompt().substitute(
            memories=untrusted(
                "memory", "\n".join(f"- {memory}" for memory in memories)
            )
        )
        return await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        {"type": "text", "text": f"\n\n{recalled}"},
                    ]
                )
            )
        )
