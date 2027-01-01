import json
import logging
from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from string import Template

from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolCall,
)
from pydantic import JsonValue

from z0_guardrail.approval.chat import address_origins, chat_history
from z0_guardrail.approval.schemas import Judgement, Policy
from z0_guardrail.approval.settings import ApprovalCheckSettings
from z0_guardrail.core.enums import Origin
from z0_guardrail.core.trust import HELPER_TRUST

_PROMPT = Template(Path(__file__).with_suffix(".md").read_text())
"""What the checker is told"""


def _json(value: object) -> str:
    """value as JSON, readable in any language"""
    return json.dumps(value, ensure_ascii=False)


async def judge(
    model: Callable[[], BaseChatModel],
    policy: Policy,
    call: ToolCall,
    acts_on: dict[str, JsonValue],
    messages: Sequence[AnyMessage],
    guarded: Collection[str],
    now: str,
    mark: str,
    settings: ApprovalCheckSettings,
) -> Judgement | None:
    """How a new chat model from model judges the call of the last message, which acts
    on acts_on, at the user's time now; none when it can't be judged"""
    try:
        judgement = (
            await model()
            .with_structured_output(Judgement, method="function_calling")
            .ainvoke(
                [
                    SystemMessage(
                        _PROMPT.substitute(
                            about=policy.about,
                            risky="\n".join(f"  - {line}" for line in policy.risky)
                            or "  - Nothing in particular",
                            fine="\n".join(f"  - {line}" for line in policy.fine)
                            or "  - Nothing in particular",
                            cut=f"`{settings.cut}`",
                        )
                    ),
                    HumanMessage(
                        "\n\n".join(
                            [
                                f"It is now {now} for the user.",
                                HELPER_TRUST.wrap_untrusted(
                                    "history",
                                    "\n".join(
                                        _json(entry)
                                        for entry in chat_history(
                                            messages,
                                            call["id"],
                                            guarded,
                                            policy,
                                            settings,
                                        )
                                    ),
                                    Origin.AI,
                                ),
                                HELPER_TRUST.wrap_untrusted(
                                    "action",
                                    _json(
                                        {
                                            "action": call["name"],
                                            "arguments": call["args"],
                                        }
                                    ),
                                    Origin.AI,
                                ),
                                HELPER_TRUST.wrap_untrusted(
                                    "acts_on", _json(acts_on), Origin.OUTSIDE, mark
                                ),
                                HELPER_TRUST.wrap_untrusted(
                                    "addresses",
                                    _json(
                                        address_origins(
                                            [call["args"], acts_on], messages, policy
                                        )
                                    ),
                                    Origin.OUTSIDE,
                                    mark,
                                ),
                            ]
                        )
                    ),
                ],
                config={
                    "metadata": {
                        "lc_source": "z0_guardrail",
                        **internal_call_metadata(),
                    }
                },
            )
        )
        return Judgement.model_validate(judgement)
    except Exception:
        logging.getLogger(__name__).warning(
            "an action couldn't be checked, so it needs approval", exc_info=True
        )
        return None
