from src.features.runs.enums import RunErrorCode

REFUSED_DECISION_CODES = (RunErrorCode.invalid_resume,)
"""The error codes of a run whose decision was refused, so what it was on still waits"""

HARNESS_CLIENT = "harness"
"""The client of a run the harness starts for a task"""

WAKE_CLIENT = "harness-wake"
"""The client of a run the harness starts on a thread to tell it a task's news, which
a user's new run on the thread goes ahead of"""
