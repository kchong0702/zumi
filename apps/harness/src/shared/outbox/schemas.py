from datetime import datetime

from pydantic import BaseModel, ConfigDict

from src.shared.outbox.enums import Subject


class OutboxMessageRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The row's id, which the message queue drops a message sent again by"""

    subject: Subject
    """What the message is about, which decides who handles it"""

    message: str
    """The message as JSON"""

    attempts: int
    """How many times a process took the message, this one included"""

    created_at: datetime
    """When the change it announces happened"""
