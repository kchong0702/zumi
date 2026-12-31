from collections.abc import Callable, Collection, Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, ToolCall
from pydantic import JsonValue

from z0_guardrail.approval.checker import judge
from z0_guardrail.approval.enums import Mode, Reason
from z0_guardrail.approval.rules import runs
from z0_guardrail.approval.schemas import Policy
from z0_guardrail.approval.settings import ApprovalCheckSettings
from z0_guardrail.core.enums import Decision
from z0_guardrail.core.schemas import Verdict


def _ask(reason: Reason, message: str | None = None) -> Verdict:
    """The verdict on an action that needs a person's approval"""
    return Verdict(decision=Decision.deny, reason=reason, message=message, approval={})


class ApprovalCheck:
    def __init__(
        self,
        policy: Policy,
        model: Callable[[], BaseChatModel],
        guarded: Collection[str],
        settings: ApprovalCheckSettings,
        mark: str = "untrusted",
    ) -> None:
        """Decides by policy on calls of the guarded tools, those that change something,
        as a new chat model from model judges them within settings' limits; mark marks
        what calls act on"""
        self._policy = policy
        self._model = model
        self._guarded = guarded
        self._settings = settings
        self._mark = mark

    async def evaluate(
        self,
        call: ToolCall,
        messages: Sequence[AnyMessage],
        now: str,
        acts_on: dict[str, JsonValue] | None = None,
        mode: Mode = Mode.auto,
        always_allowed: Collection[str] = (),
    ) -> Verdict:
        """Whether the call of the last message may run at the user's time now, given
        what it changes, deletes or sends, the user's mode and the tools they always
        allow"""
        if mode == Mode.ask:
            return _ask(Reason.ask_mode)
        if call["name"] in self._policy.always_ask:
            return _ask(Reason.always_ask)
        if mode == Mode.always_approve:
            return Verdict(decision=Decision.allow, reason=Reason.always_approve_mode)
        if call["name"] in always_allowed and self._policy.can_always_allow(
            call["name"]
        ):
            return Verdict(decision=Decision.allow, reason=Reason.always_allowed)
        judgement = await judge(
            self._model,
            self._policy,
            call,
            acts_on or {},
            messages,
            self._guarded,
            now,
            self._mark,
            self._settings,
        )
        if judgement is None:
            return _ask(Reason.unchecked)
        if runs(judgement.risk, judgement.asked):
            return Verdict(
                decision=Decision.allow,
                reason=Reason.asked_for,
                message=judgement.reason,
            )
        return _ask(Reason.not_asked_for, judgement.reason)
