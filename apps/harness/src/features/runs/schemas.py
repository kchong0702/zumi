from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import Annotated, Literal
from uuid import UUID

import z0_guardrail
from ag_ui.core import RunAgentInput
from agent_runtime import RunStatus
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints
from pydantic.alias_generators import to_camel

from src.agents.enums import Mode
from src.core.config import get_settings
from src.features.runs.enums import Delivery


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
    """Where the agent's model's calls go: openai, anthropic or gateway"""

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


class RunRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: UUID
    """The run's id, the client's runId"""

    thread_id: UUID
    """The thread the run is on"""

    status: RunStatus
    """Where the run is, or how it ended"""

    error_code: str | None
    """Why the run failed, when it did"""

    error: str | None
    """The error the run failed with, for a person to read"""

    answer: str | None
    """The agent's final text, none or empty when it gave none"""

    first_token_at: datetime | None
    """When the run streamed its first text"""

    finished_at: datetime | None
    """When the harness handled the run's end, none before it does"""

    created_at: datetime
    """When the run was created"""


class RunEventRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int | None = None
    """The stored event's id, which orders a run's events; none for the frames the
    harness adds, which are not resume points"""

    data: str
    """The AG-UI event as JSON"""


class RunInputWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    turn: RunAgentInput
    """The AG-UI turn the run runs"""

    user_id: UUID
    """The user whose thread the run is on"""

    client_id: str
    """The client that sent the run, or the harness for a run it started"""

    user_text: str | None
    """The text of the user's message for the transcript, none for a run without one"""

    registered: bool
    """Whether the Zumi API registered the run, which only a user's run needs"""

    deleted: bool = False
    """Whether the user deleted the queued run's message"""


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


class UserSettings(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    approvals: z0_guardrail.Mode = z0_guardrail.Mode.auto
    """When Zumi asks the user before it changes something"""

    follow_up: Literal[Delivery.queue, Delivery.steer] = Delivery.queue
    """What a message the user sends while a run holds its thread does: waits for the
    run to end, or joins the run before its next model call"""

    capabilities_off: tuple[
        Annotated[str, StringConstraints(min_length=1, max_length=100)], ...
    ] = Field(default=(), max_length=100)
    """What the user switched off: research, or marketplace items by their ids"""

    always_allowed_tools: tuple[
        Annotated[str, StringConstraints(min_length=1, max_length=200)], ...
    ] = Field(default=(), max_length=1000)
    """The tools the user lets Zumi call without asking"""

    daily_limit: float = Field(
        default_factory=lambda: get_settings().spend.daily_limit,
        gt=0,
        allow_inf_nan=False,
    )
    """The most the user's runs may spend in a UTC day"""


class ForwardedProps(UserSettings):
    model_config = ConfigDict(extra="forbid")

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
    """Whether the user lets every later call of the tool run without asking, which
    the Zumi API keeps; the run only goes on"""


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
