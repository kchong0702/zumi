from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict

from z0_guardrail.approval.enums import RequestRelation, Risk


class Policy(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    about: str
    """What the agent is and what it can reach, for the checker"""

    always_ask: frozenset[str] = frozenset()
    """The tools the user is asked about every time, in every mode"""

    always_check: frozenset[str] = frozenset()
    """The tools the user can't always allow, since a call can give itself later
    permission"""

    risky: tuple[str, ...] = ()
    """What makes an action high risk, each in a few words"""

    fine: tuple[str, ...] = ()
    """What is low risk, each in a few words"""

    asks_for_user: frozenset[str] = frozenset()
    """The lc_source of messages the app wrote that carry the user's own request, such
    as a job they scheduled"""

    @classmethod
    def load(cls, path: Path) -> Self:
        """The policy in a YAML file"""
        return cls.model_validate(yaml.safe_load(path.read_text()))

    def can_always_allow(self, tool: str) -> bool:
        """Whether the user may let every later call of the tool run"""
        return tool not in self.always_ask | self.always_check


class Judgement(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    reason: str
    """One short sentence to the user on what matters most about the action"""

    risk: Risk
    """What could go wrong if the action is a mistake"""

    request_relation: RequestRelation
    """How clearly the user asked for the action"""
