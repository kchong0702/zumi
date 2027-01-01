import json
import logging
from collections.abc import Collection, Sequence
from pathlib import Path
from string import Template

from pydantic import JsonValue

from z0_guardrail.approval.chat import address_origins, chat_history
from z0_guardrail.approval.schemas import Action, ChatEntry, Judgement, Policy
from z0_guardrail.approval.settings import ApprovalCheckSettings
from z0_guardrail.core.enums import Origin
from z0_guardrail.core.model import CheckerModel
from z0_guardrail.core.trust import HELPER_TRUST

_PROMPT = Template(Path(__file__).with_suffix(".md").read_text())
"""What the checker is told"""


def _json(value: object) -> str:
    """value as JSON, readable in any language"""
    return json.dumps(value, ensure_ascii=False)


async def judge(
    model: CheckerModel,
    policy: Policy,
    action: Action,
    acts_on: dict[str, JsonValue],
    chat: Sequence[ChatEntry],
    guarded: Collection[str],
    now: str,
    mark: str,
    settings: ApprovalCheckSettings,
) -> Judgement | None:
    """How model judges action, which acts on acts_on, after chat at the user's time
    now; none when it can't be judged"""
    try:
        answer = await model.answer(
            _PROMPT.substitute(
                about=policy.about,
                risky="\n".join(f"  - {line}" for line in policy.risky)
                or "  - Nothing in particular",
                fine="\n".join(f"  - {line}" for line in policy.fine)
                or "  - Nothing in particular",
                cut=f"`{settings.cut}`",
            ),
            "\n\n".join(
                [
                    f"It is now {now} for the user.",
                    HELPER_TRUST.wrap_untrusted(
                        "history",
                        "\n".join(
                            _json(entry)
                            for entry in chat_history(chat, guarded, policy, settings)
                        ),
                        Origin.AI,
                    ),
                    HELPER_TRUST.wrap_untrusted(
                        "action",
                        _json({"action": action.name, "arguments": action.args}),
                        Origin.AI,
                    ),
                    HELPER_TRUST.wrap_untrusted(
                        "acts_on", _json(acts_on), Origin.OUTSIDE, mark
                    ),
                    HELPER_TRUST.wrap_untrusted(
                        "addresses",
                        _json(address_origins([action.args, acts_on], chat, policy)),
                        Origin.OUTSIDE,
                        mark,
                    ),
                ]
            ),
            Judgement,
        )
        return Judgement.model_validate(answer)
    except Exception:
        logging.getLogger(__name__).warning(
            "an action couldn't be checked, so it needs approval", exc_info=True
        )
        return None
