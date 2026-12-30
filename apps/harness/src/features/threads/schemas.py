from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from src.features.threads.enums import MessageRole, ThreadKind
from src.shared.background_work.enums import BackgroundWork


class NewThread(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: ThreadKind
    """What the conversation is for, which decides the agent it is with"""

    subject: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        pattern=r"^[^/\\\p{Cc}\p{Zl}\p{Zp}.][^/\\\p{Cc}\p{Zl}\p{Zp}]*$",
    )
    """The wiki folder a note thread is about, one folder name with no slash, control
    character or leading dot, or the BackgroundWork a background thread is for"""

    @model_validator(mode="after")
    def subject_fits_the_kind(self) -> Self:
        """Refuses a note or background thread without a subject, one on another kind,
        and a background thread for work the harness doesn't have"""
        if (self.kind in (ThreadKind.note, ThreadKind.background)) != (
            self.subject is not None
        ):
            raise ValueError(
                "A note or background thread needs a subject, and no other kind has one"
            )
        if self.kind == ThreadKind.background and self.subject not in BackgroundWork:
            raise ValueError("A background thread's subject is the work it is for")
        return self


class ThreadRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: UUID
    """The thread's id, the threadId a run names"""

    user_id: UUID
    """The user it belongs to"""

    kind: ThreadKind
    """What the conversation is for"""

    subject: str | None
    """The wiki folder a note thread is about or the work a background thread is for,
    none for other kinds"""

    created_at: datetime
    """When the thread was made"""


class DeepResearchStep(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    question: str
    """The sub-question of the plan"""

    status: Literal["open", "answered", "not_found"]
    """Whether the research answered it, found no answer or hasn't marked it yet"""


class DeepResearchProgress(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    thread_id: UUID
    """The deep research thread"""

    run_id: UUID
    """Its latest run, which waits for the user, waits to start or is running"""

    status: Literal["awaiting_approval", "registering", "pending", "running"]
    """awaiting_approval while the plan waits for the user to start, edit or discard
    it, registering while the Zumi API registers the run, pending while the run waits
    for a free worker, running while the agent plans or researches"""

    question: str
    """What the user asked last on the thread, the question or a follow-up"""

    elapsed_s: float
    """Seconds since the research of that question started"""

    steps: list[DeepResearchStep] | None
    """Its plan's sub-questions, in order, none before it is written"""

    round: int | None
    """The round the research is in, 0 while the plan waits, none before it is
    written"""

    max_rounds: int | None
    """Most rounds it takes, none before the plan is written"""

    note: str | None
    """The wiki note the report updates or creates, none before the plan is written"""

    interrupt_id: str | None
    """What the user's decision on the plan answers, none unless the plan waits"""


class MessageRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: UUID
    """The message's id"""

    run_id: UUID
    """The run the message belongs to"""

    role: MessageRole
    """Who wrote it"""

    content: str
    """Its text"""

    scheduled: bool
    """Whether a job the user scheduled sent it, and not the user"""

    created_at: datetime
    """When it was written"""
