from collections.abc import Awaitable, Callable
from dataclasses import KW_ONLY, dataclass
from datetime import timedelta

from agent_runtime.worker.context import RunContext


@dataclass(frozen=True)
class RunHandler:
    run: Callable[[RunContext], Awaitable[bytes | None]]
    """Runs a run and returns its result"""

    _: KW_ONLY

    timeout: timedelta = timedelta(hours=1)
    """How long one attempt may run before it ends as an error with code timeout"""

    retry_on: tuple[type[Exception], ...] = ()
    """The errors that put the run back in the queue for another attempt"""
