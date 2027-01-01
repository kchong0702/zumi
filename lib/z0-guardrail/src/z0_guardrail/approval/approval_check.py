from collections.abc import Collection, Sequence

from pydantic import JsonValue

from z0_guardrail.approval.checker import judge
from z0_guardrail.approval.enums import Mode, Reason
from z0_guardrail.approval.judge_policy import judge_assess
from z0_guardrail.approval.schemas import Action, ChatEntry, Policy
from z0_guardrail.approval.settings import ApprovalCheckSettings
from z0_guardrail.core.enums import Decision
from z0_guardrail.core.model import CheckerModel
from z0_guardrail.core.schemas import Verdict


def _ask(reason: Reason, message: str | None = None) -> Verdict:
    """The verdict on an action that needs a person's approval"""
    return Verdict(decision=Decision.DENY, reason=reason, message=message, approval={})


class ApprovalCheck:
    def __init__(
        self,
        policy: Policy,
        model: CheckerModel,
        guarded: Collection[str],
        settings: ApprovalCheckSettings,
        mark: str = "untrusted",
    ) -> None:
        """Decides by policy on actions of the guarded tools, those that change
        something, as model judges them within settings' limits; mark marks what actions
        act on"""
        self._policy = policy
        self._model = model
        self._guarded = guarded
        self._settings = settings
        self._mark = mark

    async def evaluate(
        self,
        action: Action,
        chat: Sequence[ChatEntry],
        now: str,
        acts_on: dict[str, JsonValue] | None = None,
        mode: Mode = Mode.AUTO,
        always_allowed: Collection[str] = (),
    ) -> Verdict:
        """Whether action may run after chat at the user's time now, given what it
        changes, deletes or sends, the user's mode and the tools they always allow"""
        if mode == Mode.ASK:
            return _ask(Reason.ASK_MODE)
        if action.name in self._policy.always_ask:
            return _ask(Reason.ALWAYS_ASK)
        if action.name in always_allowed and self._policy.can_always_allow(action.name):
            return Verdict(decision=Decision.ALLOW, reason=Reason.ALWAYS_ALLOWED)
        judgement = await judge(
            self._model,
            self._policy,
            action,
            acts_on or {},
            chat,
            self._guarded,
            now,
            self._mark,
            self._settings,
        )
        if judgement is None:
            return _ask(Reason.UNCHECKED)
        if judge_assess(mode, judgement.risk, judgement.request_relation):
            return Verdict(
                decision=Decision.ALLOW,
                reason=Reason.REQUESTED,
                message=judgement.reason,
            )
        return _ask(Reason.NOT_REQUESTED, judgement.reason)
