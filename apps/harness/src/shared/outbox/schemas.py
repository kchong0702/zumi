from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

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


class OutboxPayload(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    subject: ClassVar[Subject]
    """What the messages with this payload are about"""


class RunStartedPayload(OutboxPayload):
    subject = Subject.runs_started

    run_id: str
    """The run that started"""

    user_id: UUID
    """The user whose thread the run is on"""


class CitationRefreshPayload(OutboxPayload):
    subject = Subject.citations_refresh

    user_id: UUID
    """The user whose cited reads point to an older version of the source"""

    source_id: UUID
    """The source that has a new version"""


class ThreadWakePayload(OutboxPayload):
    subject = Subject.threads_wake

    thread_id: UUID
    """The thread whose agent started the task, which the wake runs on"""

    run_id: str
    """The run whose trace the wake joins, such as the task's run that ended"""
