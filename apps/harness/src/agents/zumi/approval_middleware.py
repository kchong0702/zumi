from collections.abc import Callable, Sequence
from typing import override
from uuid import UUID

from langchain_core.callbacks import adispatch_custom_event
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import ToolCall
from langchain_core.tools import BaseTool
from langgraph.store.base import BaseStore
from pydantic import JsonValue
from x0_guardrail import Choices, GuardrailMiddleware, GuardrailState, Ruled

from src.agents.zumi.approval_choices import get_approval_mode, list_always_allowed
from src.agents.zumi.approval_policy import POLICY
from src.agents.zumi.approval_target import ReadTool, read_target
from src.agents.zumi.tell_time import user_time
from src.features.approvals.constants import ACTION_RAN
from src.features.approvals.enums import ApprovalStatus
from src.infrastructure import PRIVATE


class ApprovalMiddleware(GuardrailMiddleware):
    def __init__(
        self,
        tools: Sequence[BaseTool],
        store: BaseStore,
        user_id: UUID,
        check_model: Callable[[], BaseChatModel],
        read_tool: ReadTool,
    ) -> None:
        """Rules on user_id's calls of tools by Zumi's policy and their own choices;
        read_tool reads what a call acts on"""
        super().__init__(tools, POLICY, check_model, PRIVATE)
        self._store = store
        self._user_id = user_id
        self._read_tool = read_tool

    @override
    async def choices(self) -> Choices:
        """What the user chose in the app"""
        return Choices(
            await get_approval_mode(self._store, self._user_id),
            frozenset(await list_always_allowed(self._store, self._user_id)),
        )

    @override
    def now(self, state: GuardrailState) -> str:
        """The day and time where the user is, or in UTC"""
        timezone = state.get("timezone")
        now, known = user_time(timezone)
        return f"{now} {timezone if known else 'UTC'}"

    @override
    async def read_target(self, call: ToolCall) -> dict[str, JsonValue]:
        """What the call acts on in the user's accounts and jobs"""
        return await read_target(call["name"], call["args"], self._read_tool)

    @override
    async def ran_unasked(self, call: ToolCall, ruled: Ruled) -> None:
        """Tells of the action, so the chat shows it"""
        await adispatch_custom_event(
            ACTION_RAN,
            {
                "tool_call_id": call["id"],
                "name": call["name"],
                "args": call["args"],
                "description": ruled["shown"],
                "status": ApprovalStatus(ruled["ruling"]),
            },
        )
