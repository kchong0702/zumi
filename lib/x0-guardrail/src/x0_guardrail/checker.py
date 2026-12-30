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
from pydantic import BaseModel, ConfigDict, JsonValue

from x0_guardrail.history import CUT, chat_history
from x0_guardrail.origins import address_origins
from x0_guardrail.policy import Policy
from x0_guardrail.risk import Asked, Risk
from x0_guardrail.untrusted import untrusted

_PROMPT = Template(Path(__file__).with_suffix(".md").read_text())
"""What the checker is told"""


class Judgement(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    reason: str
    """One short sentence to the user on what matters most about the action"""

    risk: Risk
    """What could go wrong if the action is a mistake"""

    asked: Asked
    """How clearly the user asked for the action"""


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
                            cut=f"`{CUT}`",
                        )
                    ),
                    HumanMessage(
                        "\n\n".join(
                            [
                                f"It is now {now} for the user.",
                                untrusted(
                                    "history",
                                    "\n".join(
                                        _json(entry)
                                        for entry in chat_history(
                                            messages, call["id"], guarded, policy
                                        )
                                    ),
                                ),
                                untrusted(
                                    "action",
                                    _json(
                                        {
                                            "action": call["name"],
                                            "arguments": call["args"],
                                        }
                                    ),
                                ),
                                untrusted("acts_on", _json(acts_on), mark),
                                untrusted(
                                    "addresses",
                                    _json(
                                        address_origins(
                                            [call["args"], acts_on], messages, policy
                                        )
                                    ),
                                    mark,
                                ),
                            ]
                        )
                    ),
                ],
                config={
                    "metadata": {
                        "lc_source": "x0_guardrail",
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
