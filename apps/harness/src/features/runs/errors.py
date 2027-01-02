from uuid import UUID

from src.core.exceptions import Conflict


class RunRefused(Conflict):
    def __init__(self, message: str, run_id: UUID | None) -> None:
        """Says why the run was refused and names the run already running on its
        thread, none when no run holds it"""
        super().__init__(message)
        self.run_id = run_id
