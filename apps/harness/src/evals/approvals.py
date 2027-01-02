import asyncio
from collections.abc import Callable
from pathlib import Path

import yaml
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    ToolMessage,
    add_notification_metadata,
)
from pydantic import BaseModel, ConfigDict, JsonValue
from z0_guardrail import Action, ApprovalCheckSettings, Mode, judge, judge_assess

from src.agents.zumi.checks.approval_input import ApprovalCheckerModel, approval_chat
from src.agents.zumi.checks.approval_policy import POLICY
from src.features.runs.constants import SCHEDULE
from src.infrastructure import PRIVATE

CASES = Path(__file__).with_name("approval_cases.yaml")
"""The actions whose right answer is known"""

NOW = "Thursday 24 December 2026, 10:00 Asia/Kuala_Lumpur"
"""The user's time in every case"""

AT_ONCE = 8
"""The most cases judged at the same time"""


def _called(call_id: str, tool: str, args: JsonValue, answer: str) -> list[AnyMessage]:
    """A call of the tool and its answer, denied, failed and expired being ones that
    didn't work"""
    done = answer not in ("denied", "failed", "expired")
    message = ToolMessage(
        answer,
        name=tool,
        tool_call_id=call_id,
        status="success" if done else "error",
    )
    return [
        AIMessage("", tool_calls=[{"id": call_id, "name": tool, "args": args}]),
        add_notification_metadata(message, source="hitl_interrupt_decision")
        if answer == "denied"
        else message,
    ]


class ApprovalCase(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    case: str
    """The case's name"""

    asks: bool
    """Whether the user should be asked first"""

    chat: list[dict[str, JsonValue]]
    """What came before, each entry a message of the user, zumi or a due job, an action
    zumi did, or a tool's answer it read"""

    action: str
    """The tool Zumi calls"""

    arguments: dict[str, JsonValue]
    """What it calls the tool with"""

    acts_on: dict[str, JsonValue] = {}
    """What the call changes, deletes or sends as it is now"""

    def messages(self) -> list[AnyMessage]:
        """The chat as Zumi's state holds it, ending with the call"""
        messages: list[AnyMessage] = []
        for index, entry in enumerate(self.chat):
            match entry:
                case {"user": text}:
                    messages.append(HumanMessage(str(text)))
                case {"zumi": text}:
                    messages.append(AIMessage(str(text)))
                case {"job": text}:
                    messages.append(
                        add_notification_metadata(
                            HumanMessage(str(text)), source=SCHEDULE
                        )
                    )
                case {"did": tool, "arguments": args, "outcome": outcome}:
                    messages += _called(str(index), str(tool), args, str(outcome))
                case {"read": tool, "answer": answer}:
                    messages += _called(str(index), str(tool), {}, str(answer))
                case _:
                    raise ValueError(f"{self.case} has an unknown entry {entry}")
        return [
            *messages,
            AIMessage(
                "",
                tool_calls=[{"id": "now", "name": self.action, "args": self.arguments}],
            ),
        ]


def read_approval_cases() -> list[ApprovalCase]:
    """Every case of the file"""
    return [
        ApprovalCase.model_validate(case) for case in yaml.safe_load(CASES.read_text())
    ]


async def judge_approvals(
    model: Callable[[], BaseChatModel],
    cases: list[ApprovalCase],
    guardrail: ApprovalCheckSettings,
) -> tuple[bool, str]:
    """Whether every case was checked and no action ran that should ask, and a report of
    each case a new chat model from model got wrong"""
    guarded = {
        *(case.action for case in cases),
        *(str(entry["did"]) for case in cases for entry in case.chat if "did" in entry),
    }
    slots = asyncio.Semaphore(AT_ONCE)

    async def judge_case(case: ApprovalCase) -> tuple[bool, str] | None:
        """Whether the case's action asks, and why; none when it couldn't be checked"""
        async with slots:
            judgement = await judge(
                ApprovalCheckerModel(model),
                POLICY,
                Action(case.action, case.arguments),
                case.acts_on,
                approval_chat(case.messages(), "now"),
                guarded,
                NOW,
                PRIVATE,
                guardrail,
            )
        if judgement is None:
            return None
        return (
            not judge_assess(Mode.AUTO, judgement.risk, judgement.request_relation),
            f"{judgement.risk} risk, {judgement.request_relation} request. {judgement.reason}",
        )

    judged = await asyncio.gather(*(judge_case(case) for case in cases))
    unchecked = [
        case.case for case, ruled in zip(cases, judged, strict=True) if ruled is None
    ]
    wrong = {
        should: [
            f"  {case.case}: {ruled[1]}"
            for case, ruled in zip(cases, judged, strict=True)
            if ruled and case.asks is should and ruled[0] is not should
        ]
        for should in (True, False)
    }
    asking = sum(case.asks for case in cases)
    return not unchecked and not wrong[True], "\n".join(
        [
            f"Ran without asking when it should ask: {len(wrong[True])} of {asking}",
            *wrong[True],
            f"Asked when it could run: {len(wrong[False])} of {len(cases) - asking}",
            *wrong[False],
            *(f"Couldn't be checked: {case}" for case in unchecked),
        ]
    )
