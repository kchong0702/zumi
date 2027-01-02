import json
from typing import NamedTuple

from pydantic import JsonValue
from z0_guardrail import AGENT_TRUST, Origin

from src.infrastructure import PRIVATE


class Shown(NamedTuple):
    target: dict[str, JsonValue] | None
    """What the call changes, deletes or sends as it was before; none when its
    arguments say it all"""

    reason: str | None
    """The approval check's sentence to the user; none when it gave none"""


def dump_shown(shown: Shown) -> str:
    """shown as JSON inside a tag that keeps it out of the traces"""
    return AGENT_TRUST.wrap_untrusted(
        "shown",
        json.dumps(shown._asdict()).replace("</", "<\\/"),
        Origin.OUTSIDE,
        PRIVATE,
    )


def load_shown(dumped: str) -> Shown:
    """What dump_shown wrote"""
    return Shown(**json.loads(dumped.splitlines()[1]))
