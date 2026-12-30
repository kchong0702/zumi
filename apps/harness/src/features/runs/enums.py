from enum import StrEnum


class Delivery(StrEnum):
    queue = "queue"
    """The queued run runs once the thread's run ends"""

    steer = "steer"
    """The queued run's message joins the thread's running run before its next model
    call, or runs once that run ends when it never makes one"""


class RunErrorCode(StrEnum):
    recursion_limit = "recursion_limit"
    """The run took more graph steps than its recursion limit"""

    model_error = "model_error"
    """The model, or the graph around it, failed"""

    tool_error = "tool_error"
    """A tool raised, or opening the graph and what the run holds open failed"""

    call_timeout = "call_timeout"
    """A call the run made timed out"""

    plan_refused = "plan_refused"
    """The research agent's proposed plans kept failing their checks, so deep research
    ended with no plan"""

    invalid_resume = "invalid_resume"
    """The decision the run resumed with doesn't fit what the agent waits for, which
    still waits"""

    daily_limit = "daily_limit"
    """The user's daily limit refused the decision the run resumed with; what it was on
    still waits"""

    tools_unavailable = "tools_unavailable"
    """The Zumi API didn't register the run, so it could reach none of the user's
    tools"""


class RunSignal(StrEnum):
    wake = "run_wakes"
    """The task run ended, so a process wakes the agent of the thread that started the
    task"""
