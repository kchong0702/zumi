from datetime import datetime
from typing import Literal
from uuid import UUID

from ag_ui.core import RunAgentInput, RunErrorEvent, RunFinishedEvent
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from src.features.runs.enums import (
    MessageRole,
    RunErrorCode,
    RunStatus,
    Subject,
    ThreadKind,
)


class ThreadView(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: UUID
    """The thread's id, the threadId a run names"""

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


class ProviderCalls(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    provider: str
    """The service that answered the tool calls, such as brave"""

    calls: int
    """How many tool calls it answered"""


class ModelTokens(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    model: str | None
    """The model, when its chat model names it"""

    input_tokens: int
    """Every prompt token charged, cached ones included"""

    output_tokens: int
    """Every generated token, reasoning included"""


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

    calls: int
    """Times the agent called the tool"""

    failures: int
    """Calls that raised or returned an error to the model"""

    duration_ms: int
    """Time spent in all the calls, in milliseconds"""


class RunEnd(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    status: RunStatus
    """How the run ended"""

    error_code: RunErrorCode | None
    """Why the run failed, when it did"""

    error: str | None
    """The error the run failed with, for a person to read"""

    event: RunFinishedEvent | RunErrorEvent
    """The terminal event the run sent"""

    first_token_at: datetime | None
    """When the run streamed its first text"""

    finished_at: datetime
    """When the run ended"""

    answer: str
    """The agent's final text, empty when it gave none"""

    model_usage: list[ModelUsage]
    """Tokens each agent spent on each model"""

    tool_usage: list[ToolUsage]
    """Each agent's calls to each tool"""


class RecordedEvent(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The event's row id, which orders a run's events"""

    data: str
    """The AG-UI event as JSON"""


class RunView(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: str
    """The run's id, the client's runId"""

    thread_id: UUID
    """The thread the run is on"""

    status: RunStatus
    """Where the run is"""

    error_code: RunErrorCode | None
    """Why the run failed, when it did"""

    error: str | None
    """The error the run failed with, for a person to read"""

    created_at: datetime
    """When the run was created"""

    first_token_at: datetime | None
    """When the run streamed its first text"""

    finished_at: datetime | None
    """When the run ended"""


class ThreadOwner(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: UUID
    """The thread"""

    kind: ThreadKind
    """Its kind, which decides its agent"""

    user_id: UUID
    """The user it belongs to"""


class Wake(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    thread_id: UUID
    """The thread whose agent started the task, which the wake runs on"""

    run_id: str
    """The task's run that ended"""

    attempts: int
    """How many times a process took the wake, this one included"""


class RunStarted(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    run_id: str
    """The run that started"""

    user_id: UUID
    """The user whose thread the run is on"""


class OutboxMessageRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The row's id, which the message queue drops a message sent again by"""

    subject: Subject
    """The subject the message is published on"""

    message: str
    """The message as JSON"""

    created_at: datetime
    """When the change it announces happened"""


class LatestRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The run"""

    status: RunStatus
    """Where it is"""

    error_code: RunErrorCode | None
    """Why it failed, when it did"""

    answer: str | None
    """The agent's final answer, when it finished with one"""

    discarded: bool
    """Whether the user discarded the run's deep research plan"""


class DeepResearchRun(BaseModel):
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

    steps: int | None
    """How many sub-questions its plan has, none before it is written"""

    steps_done: int | None
    """How many of them are marked answered or not found, none before the plan is
    written"""

    round: int | None
    """The round the research is in, 0 while the plan waits, none before it is
    written"""

    max_rounds: int | None
    """Most rounds it takes, none before the plan is written"""

    note: str | None
    """The wiki note the report updates or creates, none before the plan is written"""


class StaleRun(BaseModel):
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

    input: RunAgentInput
    """The turn the run runs"""

    started_at: datetime
    """When a process first started the run"""

    resumable: bool
    """Whether the run started recently enough to resume, by the database's clock"""

    cancel_requested: bool
    """Whether someone asked to cancel the run"""

    attempts: int
    """Times a process took the run over, this time included"""


class PendingRun(BaseModel):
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

    input: RunAgentInput
    """The turn the run runs"""

    started_at: datetime
    """When the lease started the run"""


class UnreadableRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The run's id"""

    kind: ThreadKind
    """The kind of the run's thread, which decides its agent"""

    started_at: datetime
    """When a process first started the run"""

    error: str
    """Why the run's stored turn could not be read"""


class EndedRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    client_id: str
    """The client that sent the run, or the harness for a run it started"""

    registering: bool
    """Whether it ended while the Zumi API was registering it"""


class ThreadMessage(BaseModel):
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

    created_at: datetime
    """When it was written"""
