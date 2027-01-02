from enum import StrEnum


class RunStatus(StrEnum):
    queued = "queued"
    """Waiting behind the thread's active run"""

    pending = "pending"
    """The thread's active run, waiting for a worker"""

    running = "running"
    """Running on a worker"""

    success = "success"
    """Ended with the result its handler returned"""

    error = "error"
    """Ended with an error code, such as timeout or unhandled"""

    interrupted = "interrupted"
    """Ended waiting for an answer, which pauses its thread"""

    cancelled = "cancelled"
    """Ended before it finished, for the run's cancel reason"""


class ThreadStatus(StrEnum):
    idle = "idle"
    """No run is active"""

    busy = "busy"
    """A run is pending or running"""

    interrupted = "interrupted"
    """Paused until a run answers the run that interrupted it"""


class MultitaskStrategy(StrEnum):
    reject = "reject"
    """Refuse the run while the thread is busy"""

    enqueue = "enqueue"
    """Queue the run behind the active run"""

    steer = "steer"
    """Queue the run, so the active run may take its input"""

    interrupt = "interrupt"
    """Queue the run first and stop the active run"""


class CancelReason(StrEnum):
    requested = "requested"
    """Someone cancelled the run or its thread"""

    superseded = "superseded"
    """A run sent now, or a person's run, replaced it"""

    taken = "taken"
    """An active run took its input as a steer"""
