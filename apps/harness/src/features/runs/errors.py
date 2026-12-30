from uuid import UUID

from src.core.exceptions import Conflict


class RunExists(Exception):
    def __init__(self, thread_id: UUID) -> None:
        """Names the thread the run with the same id is on"""
        super().__init__(f"the run already exists on thread {thread_id}")
        self.thread_id = thread_id


class RunLost(Exception):
    def __init__(self, run_id: str) -> None:
        """Names the run this process no longer owns, or that already ended"""
        super().__init__(f"run {run_id} is no longer this process's to run")
        self.run_id = run_id


class ThreadBusy(Exception):
    def __init__(self, running_run_id: str | None, client_id: str | None) -> None:
        """Names the run already running on the thread and the client that sent it"""
        super().__init__(f"run {running_run_id} is already running on this thread")
        self.running_run_id = running_run_id
        self.client_id = client_id


class RunNotQueued(Exception):
    def __init__(self, run_id: str) -> None:
        """Names the run that no longer waits in its thread's queue"""
        super().__init__(f"run {run_id} is no longer queued")
        self.run_id = run_id


class RunRefused(Conflict):
    def __init__(self, message: str, run_id: str | None) -> None:
        """Says why the run was refused and names the run already running on its
        thread, none when no run holds it"""
        super().__init__(message)
        self.run_id = run_id
