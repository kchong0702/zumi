import asyncio
import logging
import operator
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, NotRequired, TypedDict, override
from uuid import UUID

from langchain.agents.middleware import (
    AgentState,
    HumanInTheLoopMiddleware,
    InterruptOnConfig,
    ToolCallRequest,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, ToolCall, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime
from langgraph.store.base import BaseStore
from langgraph.types import Command, Overwrite
from pydantic import JsonValue
from z0_guardrail import (
    Action,
    ApprovalCheck,
    ApprovalCheckSettings,
    Decision,
    Mode,
    Reason,
    Verdict,
)

from src.agents.zumi.checks.approval_choices import (
    get_approval_mode,
    list_always_allowed,
)
from src.agents.zumi.checks.approval_input import ApprovalCheckerModel, approval_chat
from src.agents.zumi.checks.approval_policy import POLICY
from src.agents.zumi.checks.approval_target import ReadTool, read_target
from src.agents.zumi.errors import UnreadableTarget
from src.clients.mcp import read_only
from src.features.approvals.enums import ApprovalStatus
from src.features.approvals.shown import Shown, dump_shown
from src.infrastructure import PRIVATE
from src.shared.time_stamp import time_stamp


class CheckedCall(TypedDict):
    verdict: dict[str, JsonValue]
    """The approval check's verdict without its message, or Zumi's own deny of a call
    on something it can't read"""

    shown: str
    """What the user is shown with the call, from dump_shown, or what Zumi is told when
    it is denied for good"""


class ActionRan(TypedDict):
    tool_call_id: str
    """The model's call"""

    name: str
    """The tool called"""

    args: dict[str, JsonValue]
    """What it was called with"""

    description: str
    """What the user is shown with the call, from dump_shown"""

    status: ApprovalStatus
    """always when the user always allows the tool, else auto"""


class ApprovalState(AgentState):
    checked_calls: NotRequired[dict[str, CheckedCall]]
    """What was decided on each call of the latest model message that changes something,
    by tool call id"""

    actions_ran: Annotated[NotRequired[list[ActionRan]], operator.add]
    """The calls that ran without asking since the agent last started"""

    timezone: NotRequired[str]
    """The IANA name of the timezone the user last wrote from"""


class ApprovalMiddleware(HumanInTheLoopMiddleware):
    state_schema = ApprovalState

    def __init__(
        self,
        tools: Sequence[BaseTool],
        store: BaseStore,
        user_id: UUID,
        check_model: Callable[[], BaseChatModel],
        guardrail: ApprovalCheckSettings,
        read_tool: ReadTool,
    ) -> None:
        """Has the approval check decide on user_id's calls of the tools not marked
        read-only, and asks the user about those that need approval; read_tool reads
        what a call acts on"""
        config = InterruptOnConfig(
            allowed_decisions=["approve", "edit", "reject"],
            description=lambda call, state, runtime: state["checked_calls"][call["id"]][
                "shown"
            ],
            when=lambda request: (
                Verdict.model_validate(
                    request.state["checked_calls"][request.tool_call["id"]]["verdict"]
                ).needs_approval
            ),
        )
        super().__init__(
            {tool.name: config for tool in tools if not read_only(tool)},
            interrupt_mode="per_call",
        )
        self._approval_check = ApprovalCheck(
            POLICY,
            ApprovalCheckerModel(check_model),
            self.interrupt_on,
            guardrail,
            PRIVATE,
        )
        self._store = store
        self._user_id = user_id
        self._read_tool = read_tool

    async def _check(
        self,
        call: ToolCall,
        messages: Sequence[AnyMessage],
        now: str,
        mode: Mode,
        always_allowed: Sequence[str],
    ) -> CheckedCall:
        """What the approval check decides on the call of the last message, and what
        the user is shown with it"""
        try:
            target = await read_target(call["name"], call["args"], self._read_tool)
        except UnreadableTarget as error:
            why = str(error)
        except Exception:
            logging.getLogger(__name__).warning(
                "what an action acts on could not be read", exc_info=True
            )
            why = "It couldn't be looked up just now"
        else:
            verdict = await self._approval_check.evaluate(
                Action(call["name"], call["args"]),
                approval_chat(messages, call["id"]),
                now,
                target,
                mode,
                always_allowed,
            )
            return CheckedCall(
                verdict=verdict.model_dump(mode="json", exclude={"message"}),
                shown=dump_shown(Shown(target or None, verdict.message)),
            )
        return CheckedCall(
            verdict=Verdict(decision=Decision.DENY, reason="unreadable").model_dump(
                mode="json"
            ),
            shown=f"This wasn't done, since what it acts on couldn't be read: {why}",
        )

    @override
    async def abefore_agent(
        self, state: ApprovalState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts with no calls that ran without asking"""
        return {"actions_ran": Overwrite([])}

    @override
    async def aafter_model(
        self, state: ApprovalState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Checks each call of the model's message that changes something"""
        messages = state["messages"]
        calls = [
            call
            for call in getattr(messages[-1], "tool_calls", [])
            if call["name"] in self.interrupt_on
        ]
        if not calls:
            return None
        now = time_stamp(datetime.now(UTC), state.get("timezone"))
        mode = await get_approval_mode(self._store, self._user_id)
        always_allowed = await list_always_allowed(self._store, self._user_id)
        checked = await asyncio.gather(
            *(self._check(call, messages, now, mode, always_allowed) for call in calls)
        )
        return {
            "checked_calls": {
                call["id"]: check for call, check in zip(calls, checked, strict=True)
            }
        }

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Runs, refuses or asks the user about the call as was decided, asking without
        the tool since LangGraph can't describe nested arguments, and records one that
        ran without asking"""
        call = request.tool_call
        if call["name"] not in self.interrupt_on:
            return await handler(request)
        checked: CheckedCall = request.state["checked_calls"][call["id"]]
        verdict = Verdict.model_validate(checked["verdict"])
        if verdict.decision == Decision.DENY and not verdict.needs_approval:
            return ToolMessage(
                checked["shown"],
                name=call["name"],
                tool_call_id=call["id"],
                status="error",
            )
        result = await super().awrap_tool_call(
            request.override(tool=None),
            lambda allowed: handler(allowed.override(tool=request.tool)),
        )
        if (
            verdict.decision != Decision.ALLOW
            or not isinstance(result, ToolMessage)
            or result.status == "error"
        ):
            return result
        return Command(
            update={
                "messages": [result],
                "actions_ran": [
                    ActionRan(
                        tool_call_id=call["id"],
                        name=call["name"],
                        args=call["args"],
                        description=checked["shown"],
                        status=ApprovalStatus.always
                        if verdict.reason == Reason.ALWAYS_ALLOWED
                        else ApprovalStatus.auto,
                    )
                ],
            }
        )
