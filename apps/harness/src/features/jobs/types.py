from datetime import timedelta

from pydantic import BaseModel, ConfigDict, JsonValue

from src.features.jobs.enums import JobKind


class ScheduledJob(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: JobKind
    """What the job does"""

    subject: str
    """What the job is about, such as a source's id; empty for a single job"""

    every: timedelta
    """The gap from one run of the job to the next"""

    state: dict[str, JsonValue]
    """The job's own facts, as its kind keeps them"""
