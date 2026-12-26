from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from ag_ui.core import RunAgentInput, RunErrorEvent, RunFinishedEvent
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from src.features.runs.enums import (
    MessageRole,
    RunErrorCode,
    RunStatus,
    ThreadKind,
)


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

    usd: Decimal
    """What the call cost in US dollars"""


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

    usd: Decimal
    """What the call cost in US dollars, 0 for a free tool"""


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


class RunEventRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The event's row id, which orders a run's events"""

    data: str
    """The AG-UI event as JSON"""


class RunRead(RunOutcome):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    id: str
    """The run's id, the client's runId"""

    thread_id: UUID
    """The thread the run is on"""

    created_at: datetime
    """When the run was created"""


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

    run_id: str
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


class LeasedRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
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

    run_id: str
    """The run the message belongs to"""

    role: MessageRole
    """Who wrote it"""

    content: str
    """Its text"""

    scheduled: bool
    """Whether a job the user scheduled sent it, and not the user"""

    created_at: datetime
    """When it was written"""
