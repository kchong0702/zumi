from collections.abc import Sequence
from typing import TYPE_CHECKING
from uuid import UUID

from agent_runtime.enums import ThreadStatus

if TYPE_CHECKING:
    from langgraph.types import Interrupt


class RuntimeStartError(Exception):
    pass


class RuntimeExited(Exception):
    pass


class RunNotFound(Exception):
    pass


class ThreadNotFound(Exception):
    pass


class RunOnOtherThread(Exception):
    pass


class ThreadNotIdle(Exception):
    def __init__(
        self, message: str, status: ThreadStatus, active_run_id: UUID | None
    ) -> None:
        """Refuse a call because the thread has an active run"""
        super().__init__(message)
        self.status = status
        self.active_run_id = active_run_id


class ThreadChanged(Exception):
    def __init__(
        self, message: str, status: ThreadStatus, interrupted_by: UUID | None
    ) -> None:
        """Refuse an answer because the thread no longer waits for the run it named"""
        super().__init__(message)
        self.status = status
        self.interrupted_by = interrupted_by


class RunNotQueued(Exception):
    pass


class LeaseLost(Exception):
    pass


class PayloadTooLarge(Exception):
    pass


class RunInterrupted(Exception):
    def __init__(
        self, *, interrupts: Sequence["Interrupt"] = (), result: bytes | None = None
    ) -> None:
        """End the run as interrupted, waiting for an answer to its interrupts"""
        super().__init__("the run is waiting for an answer")
        self.interrupts = interrupts
        self.result = result


class RunFailed(Exception):
    def __init__(
        self, code: str, message: str | None = None, *, result: bytes | None = None
    ) -> None:
        """End the run as an error with a code the runtime and this package don't use"""
        if code in {"attempts_exhausted", "drains_exhausted", "timeout", "unhandled"}:
            raise ValueError(f"{code} is an error code the runtime reserves")
        super().__init__(message or code)
        self.code = code
        self.message = message
        self.result = result


class RunDrained(Exception):
    pass
