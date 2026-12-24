import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, NamedTuple, NotRequired, TypedDict, override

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
from langgraph.types import Command
from pydantic import JsonValue

from x0_guardrail.checker import check
from x0_guardrail.decision import runs
from x0_guardrail.errors import UnreadableTarget
from x0_guardrail.policy import Mode, Policy
from x0_guardrail.untrusted import untrusted


class Choices(NamedTuple):
    mode: Mode = Mode.auto
    """When the user wants to be asked"""

    always_allowed: frozenset[str] = frozenset()
    """The tools the user always allows"""


class Ruling(StrEnum):
    ask = "ask"
    """The user is asked first"""

    auto = "auto"
    """It runs, since the checker let it or the user's mode does"""

    always = "always"
    """It runs, since the user always allows its tool"""

    unreadable = "unreadable"
    """It doesn't run, since what it acts on can't be shown to the user"""


class Shown(NamedTuple):
    target: dict[str, JsonValue] | None
    """What the call changes, deletes or sends as it was before; none when its
    arguments say it all"""

    reason: str | None
    """The checker's sentence to the user; none when it wasn't asked or failed"""


class Ruled(TypedDict):
    ruling: Ruling
    """Whether the call runs or the user is asked first"""

    shown: str
    """What the user is shown with the call, from dump_shown, or why it can't run"""


class GuardrailState(AgentState):
    rulings: NotRequired[dict[str, Ruled]]
    """The ruling on each call of the latest model message that changes something, by
    tool call id"""


def dump_shown(shown: Shown, mark: str = "untrusted") -> str:
    """shown as JSON inside a tag marked mark"""
    return untrusted("shown", json.dumps(shown._asdict()).replace("</", "<\\/"), mark)


def load_shown(dumped: str) -> Shown:
    """What dump_shown wrote"""
    return Shown(**json.loads(dumped.splitlines()[1]))


class GuardrailMiddleware(HumanInTheLoopMiddleware):
    state_schema = GuardrailState

    def __init__(
        self,
        tools: Sequence[BaseTool],
        policy: Policy,
        model: Callable[[], BaseChatModel],
        mark: str = "untrusted",
    ) -> None:
        """Rules by policy on each call of a tool of tools that isn't marked read-only,
        as a new chat model from model judges it; mark marks what calls act on"""
        config = InterruptOnConfig(
            allowed_decisions=["approve", "edit", "reject"],
            description=lambda call, state, runtime: state["rulings"][call["id"]][
                "shown"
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
        self._policy = policy
        self._model = model
        self._mark = mark

    async def choices(self) -> Choices:
        """What the user chose; override to read it from where the client keeps it"""
        return Choices()

    def now(self, state: GuardrailState) -> str:
        """The user's day and time; override when the client knows their timezone"""
        return f"{datetime.now(UTC):%A %d %B %Y, %H:%M} UTC"

    async def read_target(self, call: ToolCall) -> dict[str, JsonValue]:
        """What the call changes, deletes or sends as it is now; override when its
        arguments don't say it all, and raise UnreadableTarget when it can't be read"""
        return {}

    async def ran_unasked(self, call: ToolCall, ruled: Ruled) -> None:
        """Called once a call that ran without asking worked; override to record it"""

    async def _rule(
        self,
        call: ToolCall,
        messages: Sequence[AnyMessage],
        choices: Choices,
        now: str,
    ) -> Ruled:
        """Whether the call of the last message runs or the user is asked first"""
        try:
            target = await self.read_target(call)
        except UnreadableTarget as error:
            return Ruled(ruling=Ruling.unreadable, shown=str(error))
        except Exception:
            logging.getLogger(__name__).warning(
                "what an action acts on could not be read", exc_info=True
            )
            return Ruled(
                ruling=Ruling.unreadable, shown="It couldn't be looked up just now"
            )
        reason = None
        if choices.mode == Mode.ask or call["name"] in self._policy.always_ask:
            ruling = Ruling.ask
        elif choices.mode == Mode.always_approve:
            ruling = Ruling.auto
        elif call["name"] in choices.always_allowed and self._policy.can_always_allow(
            call["name"]
        ):
            ruling = Ruling.always
        else:
            verdict = await check(
                self._model,
                self._policy,
                call,
                target,
                messages,
                self.interrupt_on,
                now,
                self._mark,
            )
            ruling = (
                Ruling.auto
                if verdict and runs(verdict.risk, verdict.asked)
                else Ruling.ask
            )
            reason = verdict and verdict.reason
        return Ruled(
            ruling=ruling, shown=dump_shown(Shown(target or None, reason), self._mark)
        )

    @override
    async def aafter_model(
        self, state: GuardrailState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Rules on each call of the model's message that changes something"""
        messages = state["messages"]
        calls = [
            call
            for call in getattr(messages[-1], "tool_calls", [])
            if call["name"] in self.interrupt_on
        ]
        if not calls:
            return None
        choices = await self.choices()
        rulings = await asyncio.gather(
            *(self._rule(call, messages, choices, self.now(state)) for call in calls)
        )
        return {
            "rulings": {
                call["id"]: ruled for call, ruled in zip(calls, rulings, strict=True)
            }
        }

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Asks the user first when ruled so, without the tool since LangGraph can't
        describe nested arguments"""
        call = request.tool_call
        if call["name"] not in self.interrupt_on:
            return await handler(request)
        ruled: Ruled = request.state["rulings"][call["id"]]
        if ruled["ruling"] == Ruling.unreadable:
            return ToolMessage(
                "This wasn't done, since what it acts on couldn't be read: "
                + ruled["shown"],
                name=call["name"],
                tool_call_id=call["id"],
                status="error",
            )
        result = await super().awrap_tool_call(
            request.override(tool=None),
            lambda allowed: handler(allowed.override(tool=request.tool)),
        )
        if ruled["ruling"] != Ruling.ask and not (
            isinstance(result, ToolMessage) and result.status == "error"
        ):
            await self.ran_unasked(call, ruled)
        return result
