from src.features.runs.enums import RunErrorCode, RunStatus

ACTIVE_STATUSES = (RunStatus.registering, RunStatus.pending, RunStatus.running)
"""The statuses of a run that holds its thread, of which a thread has at most one"""

OPEN_STATUSES = (*ACTIVE_STATUSES, RunStatus.queued)
"""The statuses of a run that hasn't ended: an active one's, and queued"""

REFUSED_DECISION_CODES = (RunErrorCode.invalid_resume, RunErrorCode.daily_limit)
"""The error codes of a run whose decision was refused, so what it was on still waits"""

RUN_QUEUED = "run_queued"
"""The name of the custom event a run queued behind its thread's active run sends
after RUN_STARTED"""

MEMORY_AGENT = "memory"
"""The agent the calls Hindsight's model makes are saved as, each with its id in
Hindsight as run_id"""
