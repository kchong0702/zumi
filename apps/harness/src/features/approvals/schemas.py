from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue

from src.features.approvals.enums import ApprovalStatus


class Approval(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """Its interrupt's id, or for one that ran without asking its run and tool call"""

    run_id: UUID
    """The run that asked, or that ran it without asking"""

    tool_call_id: str | None
    """The model's call; none for what the account's provider asks"""

    tool: str
    """The tool called, such as gmail_send_message"""

    args: dict[str, JsonValue]
    """What it is called with, as the user edited it when they did"""

    details: str | None
    """What the call is about when its arguments don't say, such as the job to delete"""

    reason: str | None
    """The checker's sentence to the user; none when it wasn't asked or failed"""

    status: ApprovalStatus
    """Whether it waits for the user, or how it was settled"""

    expires_at: datetime | None = None
    """Until when it waits for the user; none when it ran without asking"""
