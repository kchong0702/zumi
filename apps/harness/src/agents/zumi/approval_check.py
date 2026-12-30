import json
from collections.abc import Callable
from functools import cache
from pathlib import Path
from string import Template

import structlog
from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, ConfigDict, JsonValue

from src.agents.prompt import read_prompt
from src.agents.untrusted import untrusted


class ApprovalVerdict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    reason: str
    """Why, in one sentence"""

    approved: bool
    """Whether the reply already says yes to what would run now"""


@cache
def _check_prompt() -> Template:
    """What the model is asked to judge the user's reply with"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


async def approves_rewrite(
    model: Callable[[], BaseChatModel],
    shown: dict[str, JsonValue],
    reply: str,
    rewritten: dict[str, JsonValue],
) -> bool:
    """Whether the user's reply to shown already says yes to rewritten, as a new chat
    model from model judges; false when it can't be judged"""
    try:
        verdict = (
            await model()
            .with_structured_output(ApprovalVerdict, method="function_calling")
            .ainvoke(
                [
                    HumanMessage(
                        _check_prompt().substitute(
                            shown=untrusted(
                                "shown", json.dumps(shown, ensure_ascii=False)
                            ),
                            reply=untrusted("reply", reply),
                            rewritten=untrusted(
                                "rewritten", json.dumps(rewritten, ensure_ascii=False)
                            ),
                        )
                    )
                ],
                config={
                    "metadata": {"lc_source": "approval", **internal_call_metadata()}
                },
            )
        )
        return ApprovalVerdict.model_validate(verdict).approved
    except Exception:
        structlog.stdlib.get_logger().warning(
            "the approval check failed, so the user is asked", exc_info=True
        )
        return False
