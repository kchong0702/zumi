from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from enum import StrEnum
from typing import Any, NotRequired, TypedDict, override
from uuid import UUID

import structlog
from langchain.agents.middleware import (
    AgentState,
    HumanInTheLoopMiddleware,
    InterruptOnConfig,
    ToolCallRequest,
)
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    ToolCall,
    ToolMessage,
    get_notification_metadata,
)
from langchain_core.tools import BaseTool
from langgraph.config import get_config
from langgraph.runtime import Runtime
from langgraph.store.base import BaseStore
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.zumi.approval_actions import action
from src.agents.zumi.approval_check import approves_rewrite
from src.agents.zumi.approval_choices import get_approval_mode, list_always_allowed
from src.agents.zumi.approval_target import ReadTool, read_target
from src.agents.zumi.errors import UnreadableTarget
from src.features.approvals.constants import ACTION_RAN
from src.features.approvals.enums import ApprovalMode, ApprovalStatus
from src.features.approvals.repository import get_approval
from src.features.approvals.schemas import Approval
from src.features.approvals.target import dump_target


class Ruling(StrEnum):
    ask = "ask"
    """The user is asked first"""

    minor = "minor"
    """It runs, since it doesn't matter enough to ask"""

    auto = "auto"
    """It runs, since the user already said yes to it"""

    always = "always"
    """It runs, since the user always allows its tool"""

    unreadable = "unreadable"
    """It doesn't run, since what it acts on can't be shown to the user"""


class Ruled(TypedDict):
    ruling: Ruling
    """Whether the call runs or the user is asked first"""

    target: str
    """What the call acts on, from dump_target, or why that couldn't be read"""


class ApprovalState(AgentState):
    rulings: NotRequired[dict[str, Ruled]]
    """The ruling on each call of the latest model message that changes something, by
    tool call id"""

    spent_approval: NotRequired[str]
    """The approval whose reply already let a rewritten action run"""


def _replies(messages: Sequence[AnyMessage], tool_call_id: str) -> str:
    """What the user typed since the model made the call"""
    called = next(
        (
            index
            for index, message in enumerate(messages)
            if isinstance(message, AIMessage)
            and any(call["id"] == tool_call_id for call in message.tool_calls)
        ),
        len(messages),
    )
    return "\n\n".join(
        message.text
        for message in messages[called:]
        if isinstance(message, HumanMessage)
        and get_notification_metadata(message) is None
    )


class ApprovalMiddleware(HumanInTheLoopMiddleware):
    state_schema = ApprovalState

    def __init__(
        self,
        tools: Sequence[BaseTool],
        sessions: async_sessionmaker[AsyncSession],
        expires_after: timedelta,
        store: BaseStore,
        user_id: UUID,
        check_model: Callable[[], BaseChatModel],
        read_tool: ReadTool,
    ) -> None:
        """Asks user_id before a tool of tools that changes something runs, as they
        chose; check_model judges a typed reply, read_tool reads what a call acts on"""
        config = InterruptOnConfig(
            allowed_decisions=["approve", "edit", "reject"],
            description=lambda call, state, runtime: state["rulings"][call["id"]][
                "target"
            ],
            when=lambda request: (
                request.state["rulings"][request.tool_call["id"]]["ruling"]
                == Ruling.ask
            ),
        )
        super().__init__(
            {
                tool.name: config
                for tool in tools
                if not (tool.metadata or {}).get("readOnlyHint")
            },
            interrupt_mode="per_call",
        )
        self._sessions = sessions
        self._expires_after = expires_after
        self._store = store
        self._user_id = user_id
        self._check_model = check_model
        self._read_tool = read_tool

    async def _said_yes(
        self, call: ToolCall, messages: Sequence[AnyMessage], shown: Approval
    ) -> bool:
        """Whether call is the action the user was shown, changed only as the reply
        that said yes to it asked"""
        rewritable = action(call["name"]).rewritable
        if shown.tool != call["name"] or not rewritable:
            return False
        kept, fixed = (
            {key: value for key, value in args.items() if key not in rewritable}
            for args in (call["args"], shown.args)
        )
        reply = _replies(messages, shown.tool_call_id)
        return (
            kept == fixed
            and bool(reply)
            and await approves_rewrite(
                self._check_model, shown.args, reply, call["args"]
            )
        )

    @override
    async def aafter_model(
        self, state: ApprovalState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Rules on each call of the model's message that changes something: whether it
        runs or the user is asked first"""
        calls = [
            call
            for call in getattr(state["messages"][-1], "tool_calls", [])
            if call["name"] in self.interrupt_on
        ]
        if not calls:
            return None
        asks_all = (
            await get_approval_mode(self._store, self._user_id) == ApprovalMode.manual
        )
        allowed = await list_always_allowed(self._store, self._user_id)
        config = get_config()
        answered = config["metadata"].get("approval")
        shown = (
            None
            if answered is None or answered == state.get("spent_approval")
            else await get_approval(
                self._sessions,
                UUID(config["configurable"]["thread_id"]),
                answered,
                self._expires_after,
            )
        )
        rulings: dict[str, Ruled] = {}
        spent: dict[str, str] = {}
        for call in calls:
            known = action(call["name"])
            try:
                target = await read_target(call["name"], call["args"], self._read_tool)
            except UnreadableTarget as error:
                rulings[call["id"]] = {
                    "ruling": Ruling.unreadable,
                    "target": str(error),
                }
                continue
            except Exception:
                structlog.stdlib.get_logger().warning(
                    "what an action acts on could not be read", exc_info=True
                )
                rulings[call["id"]] = {
                    "ruling": Ruling.unreadable,
                    "target": "The account didn't answer",
                }
                continue
            if asks_all:
                ruling = Ruling.ask
            elif not known.asks(call["args"], target):
                ruling = Ruling.minor
            elif known.can_always_allow and call["name"] in allowed:
                ruling = Ruling.always
            elif (
                shown is not None
                and shown.status == ApprovalStatus.replaced
                and not spent
                and await self._said_yes(call, state["messages"], shown)
            ):
                ruling = Ruling.auto
                spent = {"spent_approval": shown.id}
            else:
                ruling = Ruling.ask
            rulings[call["id"]] = {
                "ruling": ruling,
                "target": dump_target(target),
            }
        return {"rulings": rulings, **spent}

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Asks the user first when ruled so, without the tool since LangGraph can't
        describe nested arguments, and tells of one they had already allowed"""
        call = request.tool_call
        if call["name"] not in self.interrupt_on:
            return await handler(request)
        ruled: Ruled = request.state["rulings"][call["id"]]
        ruling, target = ruled["ruling"], ruled["target"]
        if ruling == Ruling.unreadable:
            return ToolMessage(
                f"This wasn't done, since what it acts on couldn't be read: {target}",
                name=call["name"],
                tool_call_id=call["id"],
                status="error",
            )
        result = await super().awrap_tool_call(
            request.override(tool=None),
            lambda allowed: handler(allowed.override(tool=request.tool)),
        )
        if ruling in (Ruling.auto, Ruling.always) and not (
            isinstance(result, ToolMessage) and result.status == "error"
        ):
            await adispatch_custom_event(
                ACTION_RAN,
                {
                    "tool_call_id": call["id"],
                    "name": call["name"],
                    "args": call["args"],
                    "description": target,
                    "status": ApprovalStatus(ruling),
                },
            )
        return result
