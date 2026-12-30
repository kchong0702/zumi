from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from src.features.threads.enums import ThreadKind


class DayUsage(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    day: date
    """The UTC day"""

    runs: int
    """The runs that called a model or a tool that day"""

    cost: float
    """What those calls cost"""


class ModelCost(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    agent: str
    """The agent that called the model"""

    model: str | None
    """The model, when its chat model names it"""

    tokens: int
    """Input and output tokens"""

    cost: float
    """What they cost, 0 for a model without a price"""


class ToolCost(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    tool: str
    """The tool's name, such as web_search"""

    provider: str | None
    """The service that answered, for a tool that reports one, such as tavily"""

    calls: int
    """Times the tool was called"""

    failures: int
    """Calls that raised or returned an error to the model"""

    cost: float | None
    """What the calls cost, none when they were free"""


class RunCost(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    run_id: UUID
    """The run's id"""

    thread_id: UUID
    """The thread the run is on"""

    kind: ThreadKind
    """The kind of the run's thread"""

    question: str | None
    """The user's text the run answered, none for a run without one"""

    finished_at: datetime
    """When the run ended"""

    tokens: int
    """Input and output tokens"""

    cost: float
    """What the run cost"""


class UsageSummary(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    days: list[DayUsage]
    """Each day, oldest first, also those with nothing"""

    models: list[ModelCost]
    """Each agent's use of each model, most expensive first"""

    tools: list[ToolCost]
    """The use of each tool by provider, most expensive first"""

    top_runs: list[RunCost]
    """The most expensive runs that still exist, most expensive first"""

    default_run_limit: float
    """The most one run may cost for a user who set no limit"""

    default_daily_limit: float
    """The most a UTC day may cost for a user who set no limit"""

    currency: str
    """The currency of every cost and limit here, such as USD"""
