from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import Literal
from uuid import UUID

from ag_ui.core import ResumeEntry, RunAgentInput, RunErrorEvent, RunFinishedEvent
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from pydantic.alias_generators import to_camel

from src.agents.enums import Mode
from src.features.runs.enums import RunErrorCode, RunStatus
from src.features.threads.enums import ThreadKind


class ModelUsage(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    agent: str
    """The agent that called the model, such as sothoth or a subagent"""

    provider: str
    """The provider the agent's model family runs on: openai, anthropic or gateway"""

    model: str | None
    """The model, such as gpt-6-luna, when its chat model names it"""

    input_tokens: int
    """Every prompt token charged, cached ones included"""

    output_tokens: int
    """Every generated token, reasoning included"""

    reasoning_tokens: int
    """Output tokens spent on reasoning"""

    cached_input_tokens: int
    """Input tokens read from the provider's cache"""

    cache_write_input_tokens: int
    """Input tokens written to the provider's cache"""

    created_at: datetime = Field(default_factory=partial(datetime.now, UTC))
    """When the call ended, which its saved row keeps"""

    cost: Decimal
    """What the call cost"""

    currency: str
    """The currency of the cost, such as USD"""


class MemoryCall(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: UUID
    """The call's id in Hindsight, which never changes"""

    model: str | None
    """The model called, such as glm-5.3"""

    ended_at: datetime
    """When the call ended"""

    input_tokens: int | None
    """Every prompt token, cached ones included, none when none were reported"""

    output_tokens: int | None
    """The generated tokens without reasoning, none when none were reported"""

    cached_tokens: int | None
    """Input tokens read from the provider's cache, none when none were reported"""

    thoughts_tokens: int | None
    """Output tokens spent on reasoning, none when none were reported"""


class ToolUsage(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    agent: str
    """The agent that called the tool"""

    tool: str
    """The tool's name, such as web_search"""

    provider: str | None
    """The service that answered, for a tool that reports one, such as public_sites"""

    failed: bool
    """Whether the call raised or returned an error to the model"""

    duration_ms: int
    """How long the call took, in milliseconds"""

    created_at: datetime = Field(default_factory=partial(datetime.now, UTC))
    """When the call ended, which its saved row keeps"""

    cost: Decimal
    """What the call cost, 0 for a free tool"""

    currency: str
    """The currency of the cost, such as USD"""


class RunOutcome(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    status: RunStatus
    """Where the run is, or how it ended"""

    error_code: RunErrorCode | None
    """Why the run failed, when it did"""

    error: str | None
    """The error the run failed with, for a person to read"""

    answer: str | None
    """The agent's final text, none or empty when it gave none"""

    first_token_at: datetime | None
    """When the run streamed its first text"""

    finished_at: datetime | None
    """When the run ended, none before it does"""


class RunResult(RunOutcome):
    event: RunFinishedEvent | RunErrorEvent
    """The terminal event the run sent"""


class RunRead(RunOutcome):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    id: UUID
    """The run's id, the client's runId"""

    thread_id: UUID
    """The thread the run is on"""

    created_at: datetime
    """When the run was created"""


class RunEventRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The event's row id, which orders a run's events"""

    data: str
    """The AG-UI event as JSON"""


class LeasedRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: UUID
    """The run's id"""

    kind: ThreadKind
    """The kind of the run's thread, which decides its agent"""

    user_id: UUID
    """The user the run's thread belongs to"""

    client_id: str
    """The client that sent the run, or the harness for a run it started"""

    status: RunStatus
    """Where the run is, or was just before it ended"""

    input: RunAgentInput | None
    """The turn the run runs, none when the saved one can't be read"""

    traceparent: str | None
    """The trace of the request that sent the run, none when it wasn't traced"""

    started_at: datetime | None
    """When a process first started the run, none before one did"""

    attempts: int
    """Times a process took the run over, this time included"""

    resumable: bool
    """Whether the run hasn't ended and started recently enough to resume, by the
    database's clock"""

    cancel_requested: bool
    """Whether someone asked to cancel the run"""


class RunConflict(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    message: str
    """Why the run was refused"""

    run_id: UUID | None
    """The run already running on the thread, or none when the run id is taken on
    another thread"""


class AnswerToSave(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    run_id: UUID
    """The run that sent the answer"""

    message_id: str = Field(min_length=1)
    """The messageId the answer was sent under"""


class ForwardedProps(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    mode: Mode = Mode.normal
    """How the user asked for the message to be answered"""

    refresh: UUID | None = None
    """The cited source a run on a source refresh thread refreshes, given on those
    threads only"""

    source: Literal["real", "eval", "schedule"] = "real"
    """What started the run: the user, a due job or source refresh, or an eval command,
    whose traces stay out of the online judges and the review queue"""

    timezone: str | None = Field(
        default=None, max_length=64, pattern=r"^[A-Za-z0-9_+/-]+$"
    )
    """The IANA name of the timezone the user is in, such as Europe/Paris"""

    save: AnswerToSave | None = None
    """An earlier answer of the research agent's in the thread to save as a note in
    the user's wiki"""

    approval: str | None = Field(default=None, max_length=64)
    """The action waiting for the user that they were shown when they sent the
    message, which a plain yes allows and any other message turns down"""

    open_note: str | None = Field(
        default=None, max_length=1024, pattern=r"^[^\p{Cc}\p{Zl}\p{Zp}]+\.md$"
    )
    """The wiki page the user has open beside a subject chat, as its path from the
    wiki's root"""


class Allow(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    type: Literal["approve"]
    """The user lets the action run as shown"""

    always: bool = False
    """Whether every later call of the tool may run without asking"""


class AllowEdited(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    type: Literal["edit"]
    """The user lets the action run with their changes"""

    args: dict[str, JsonValue]
    """What the tool is called with instead"""


class Deny(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    type: Literal["reject"]
    """The user says no"""


class Choose(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    type: Literal["choose"]
    """The user answers what the account's provider asked them"""

    choice: str
    """The value of the provider's choice they picked"""


class Answers(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    resume: list[ResumeEntry]
    """The answer to each interrupt, as the agent's graph takes it"""

    always_allowed: frozenset[str] = frozenset()
    """The tools the user allows from now on"""
