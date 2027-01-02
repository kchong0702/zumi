from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class TaskThreadMetadata(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    parent_thread_id: UUID
    """The caller's thread that starts the task"""


class ThreadCreate(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    metadata: TaskThreadMetadata
    """What the new thread is a task of"""


class ThreadSearch(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    ids: list[UUID] | None = None
    """Only these threads, when given"""

    limit: int = Field(default=10, ge=1, le=1000)
    """The most threads to answer with"""

    offset: int = Field(default=0, ge=0)
    """How many threads to skip first"""


class TaskInputMessage(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    role: Literal["user"]
    """Who sent the message, always the agent that starts the task"""

    content: str = Field(min_length=1)
    """What the task is asked to do"""


class TaskInput(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    messages: list[TaskInputMessage] = Field(min_length=1, max_length=1)
    """The one message the run starts on"""


class RunCreate(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    assistant_id: str
    """The graph the run runs on"""

    input: TaskInput
    """The run's message"""

    multitask_strategy: Literal["reject", "interrupt", "enqueue"] = "reject"
    """What the run does while another holds the thread: refuse, cancel that run, or
    wait for it"""


class TaskRunRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run_id: UUID
    """The run's id"""

    thread_id: UUID
    """The task thread it runs on"""

    assistant_id: str
    """The graph it runs on"""

    created_at: datetime
    """When it was created"""

    updated_at: datetime
    """When it last changed"""

    status: Literal["pending", "running", "error", "success", "timeout", "interrupted"]
    """Where it is, or how it ended; interrupted is a cancelled run"""

    metadata: dict[str, JsonValue]
    """Nothing the harness keeps"""

    multitask_strategy: Literal["reject", "interrupt", "enqueue"] | None
    """None: the harness doesn't say how the run was queued"""


class TaskThreadRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    thread_id: UUID
    """The task thread's id, the task's id"""

    created_at: datetime
    """When it was created"""

    updated_at: datetime
    """When it last changed"""

    metadata: TaskThreadMetadata
    """What it is a task of"""

    status: Literal["idle", "busy", "interrupted", "error"]
    """Whether a run holds it, it waits for the user or its latest run failed"""

    values: dict[str, list[dict[str, str]]]
    """The report of its latest run as its last message, cut and marked untrusted"""

    interrupts: dict[str, list[dict[str, JsonValue]]]
    """Always empty: the user answers a task's questions on its own thread"""
