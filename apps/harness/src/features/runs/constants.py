from src.features.runs.enums import RunStatus

ACTIVE_STATUSES = (RunStatus.registering, RunStatus.pending, RunStatus.running)
"""The statuses of a run that holds its thread, of which a thread has at most one"""
