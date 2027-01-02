from src.features.runs.enums import RunErrorCode

REFUSED_DECISION_CODES = (RunErrorCode.invalid_resume,)
"""The error codes of a run whose decision was refused, so what it was on still waits"""

RUN_QUEUED = "run_queued"
"""The name of the custom event a run queued behind its thread's active run sends
after RUN_STARTED"""

MEMORY_AGENT = "memory"
"""The agent the calls Hindsight's model made were saved as, each with its id in
Hindsight as run_id, in rows saved before the MCP server kept memories"""

RESEARCH = "research"
"""The capability that is the research agent, in capabilities_off"""

HARNESS_CLIENT = "harness"
"""The client of a run the harness starts for a task"""

WAKE_CLIENT = "harness-wake"
"""The client of a run the harness starts on a thread to tell it a task's news, which
a user's new run on the thread goes ahead of"""

SCHEDULE = "schedule"
"""The source of a run the Zumi API starts for a due job, and of its message's
notification metadata"""
