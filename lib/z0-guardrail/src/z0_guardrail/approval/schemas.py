from dataclasses import dataclass
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, JsonValue

from z0_guardrail.approval.enums import Outcome, RequestRelation, Risk


@dataclass(frozen=True)
class UserMessage:
    text: str
    """What it says"""

    through: str | None = None
    """What the app sent it for, such as a scheduled job; none when the user typed it"""


@dataclass(frozen=True)
class AgentMessage:
    text: str
    """What the agent said, empty when it only acted"""


@dataclass(frozen=True)
class Action:
    name: str
    """The tool the agent calls"""

    args: dict[str, JsonValue]
    """What it calls the tool with"""


@dataclass(frozen=True)
class PastAction(Action):
    outcome: Outcome
    """What came of it"""

    answer: str = ""
    """What the tool answered, empty when it hasn't"""


type ChatEntry = UserMessage | AgentMessage | PastAction
"""One thing in the chat, in the order it happened"""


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
    """What a message the app sent can be through and still be the user's own request,
    such as a job they scheduled"""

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
