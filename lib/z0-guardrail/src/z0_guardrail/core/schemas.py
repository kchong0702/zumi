from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, JsonValue

from z0_guardrail.core.enums import Asked, Decision, Risk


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


class Verdict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    decision: Decision
    """Whether the action may run"""

    reason: str
    """What decided it, a Reason or a code of the client's own"""

    message: str | None = None
    """One sentence to a person on what matters most about the action; none when no
    checker wrote one"""

    approval: dict[str, JsonValue] | None = None
    """Only with deny: the action may run once a person approves it; empty, since how
    to ask is up to the client"""

    @property
    def needs_approval(self) -> bool:
        """Whether a person can still let the denied action run"""
        return self.approval is not None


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
