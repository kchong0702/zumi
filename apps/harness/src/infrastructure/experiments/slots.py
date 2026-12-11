from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager

from src.infrastructure.experiments.errors import ExperimentUnrunnable


class ExperimentSlots:
    def __init__(self, max_running: int) -> None:
        """Counts the experiments this process runs, by who runs them"""
        self._max_running = max_running
        self._running: Counter[str] = Counter()

    @contextmanager
    def held(self, holder: str, max_held: int) -> Iterator[None]:
        """Holds a slot while one of holder's experiments runs; raises
        ExperimentUnrunnable when the process runs max_running already or holder
        max_held"""
        if self._running.total() >= self._max_running:
            raise ExperimentUnrunnable(
                "As many experiments as the harness runs at once are running: try "
                "again later"
            )
        if self._running[holder] >= max_held:
            raise ExperimentUnrunnable(
                "As many of your experiments as may run at once are running: run "
                "this one once one of them ends"
            )
        self._running[holder] += 1
        try:
            yield
        finally:
            self._running[holder] -= 1
            if not self._running[holder]:
                del self._running[holder]
