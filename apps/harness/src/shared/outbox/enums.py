from enum import StrEnum


class Subject(StrEnum):
    runs_started = "runs.started"
    """A run the harness started itself started, so its events can be streamed; sent
    to the message queue"""

    citations_refresh = "citations.refresh"
    """A cited source has a new version, so a refresh run is due for a user citing an
    older one; sent to the message queue"""

    threads_wake = "threads.wake"
    """A task run ended, so the agent of the thread that started the task is due to
    hear of it; handled by the harness itself"""
