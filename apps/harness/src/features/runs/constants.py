from src.features.runs.enums import RunStatus

ACTIVE_STATUSES = (RunStatus.registering, RunStatus.pending, RunStatus.running)
"""The statuses of a run that holds its thread, of which a thread has at most one"""

OPEN_STATUSES = (*ACTIVE_STATUSES, RunStatus.queued)
"""The statuses of a run that hasn't ended: an active one's, and queued"""

RUN_QUEUED = "run_queued"
"""The name of the custom event a run queued behind its thread's active run sends
after RUN_STARTED"""
