from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue

from src.features.approvals.enums import ApprovalStatus


class ApprovalChoice(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    value: str
    """What the provider is told when the user picks it"""

    label: str
    """The provider's words for it"""

    kind: Literal["once", "always", "deny"]
    """Whether it lets this call run, this and later ones, or none"""


class ApprovalQuestion(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    provider: str
    """The provider's name, such as Google"""

    title: str
    """What the provider asks"""

    message: str
    """What the provider says of the call, in Markdown"""

    choices: tuple[ApprovalChoice, ...]
    """The provider's own answers, one of which the user picks"""


class Approval(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """Its interrupt's id, or for one that ran without asking its run and tool call"""

    run_id: UUID
    """The run that asked, or that ran it without asking"""

    tool_call_id: str
    """The model's call"""

    tool: str
    """The tool called, such as gmail_send_message"""

    args: dict[str, JsonValue]
    """What it is called with, as the user edited it when they did"""

    target: dict[str, JsonValue] | None
    """What the call changes, deletes or sends as it was before, named like the tool's
    arguments; none when they say it all"""

    reason: str | None
    """The checker's sentence to the user; none when it wasn't asked or failed"""

    question: ApprovalQuestion | None = None
    """What the account's provider, such as Google, asked the user about the call"""

    status: ApprovalStatus
    """Whether it waits for the user, or how it was settled"""

    expires_at: datetime | None = None
    """Until when it waits for the user; none when it ran without asking"""
