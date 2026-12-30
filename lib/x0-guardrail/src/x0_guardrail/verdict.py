from enum import StrEnum

from pydantic import BaseModel, ConfigDict, JsonValue


class Decision(StrEnum):
    allow = "allow"
    """The action may run"""

    deny = "deny"
    """The action must not run, unless the verdict has an approval and it is given"""


class Reason(StrEnum):
    asked_for = "asked_for"
    """The user asked for it clearly enough for its risk"""

    always_allowed = "always_allowed"
    """The user always allows its tool"""

    always_approve_mode = "always_approve_mode"
    """The user's mode lets it run"""

    ask_mode = "ask_mode"
    """The user's mode asks about every action"""

    always_ask = "always_ask"
    """The policy asks about its tool every time"""

    not_asked_for = "not_asked_for"
    """The user didn't ask for it clearly enough for its risk"""

    unchecked = "unchecked"
    """The checker failed"""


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
