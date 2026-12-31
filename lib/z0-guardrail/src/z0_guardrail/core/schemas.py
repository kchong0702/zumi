from pydantic import BaseModel, ConfigDict, JsonValue

from z0_guardrail.core.enums import Decision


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
