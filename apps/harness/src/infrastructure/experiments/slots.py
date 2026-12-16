from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from src.core.config import ExperimentSettings
from src.infrastructure.experiments.errors import ExperimentUnrunnable


class ExperimentSlots:
    def __init__(self, settings: ExperimentSettings) -> None:
        """Counts the experiments this process runs, and those of each user and each
        research call"""
        self._settings = settings
        self._running = 0
        self._held: Counter[str] = Counter()

    @contextmanager
    def held(self, user_id: UUID, scope_id: str | None) -> Iterator[None]:
        """Holds a slot while one of the user's experiments runs, in research call
        scope_id or, when none, from the editor; raises ExperimentUnrunnable when the
        process runs max_running already, the user max_running_per_user or the
        research call max_running_per_call"""
        caps = {
            f"user {user_id}": self._settings.max_running_per_user,
            **(
                {}
                if scope_id is None
                else {f"research call {scope_id}": self._settings.max_running_per_call}
            ),
        }
        if self._running >= self._settings.max_running:
            raise ExperimentUnrunnable(
                "As many experiments as the harness runs at once are running: try "
                "again later"
            )
        if any(self._held[holder] >= cap for holder, cap in caps.items()):
            raise ExperimentUnrunnable(
                "As many of your experiments as may run at once are running: run "
                "this one once one of them ends"
            )
        self._running += 1
        self._held.update(caps.keys())
        try:
            yield
        finally:
            self._running -= 1
            self._held.subtract(caps.keys())
            for holder in caps:
                if not self._held[holder]:
                    del self._held[holder]
