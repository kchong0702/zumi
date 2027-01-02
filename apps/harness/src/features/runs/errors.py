from uuid import UUID

from pydantic_core import ErrorDetails

from src.core.exceptions import Conflict, ServiceException


class RunRefused(Conflict):
    def __init__(self, message: str, run_id: UUID | None) -> None:
        """Says why the run was refused and names the run already running on its
        thread, none when no run holds it"""
        super().__init__(message)
        self.run_id = run_id


class InvalidAnswer(Exception):
    def __init__(self, errors: list[ErrorDetails]) -> None:
        """Holds why an answer fits none of the answers an action takes"""
        super().__init__("the answer fits none of the answers an action takes")
        self.errors = errors


class DailyLimitReached(ServiceException):
    status_code = 402
    """The user's runs spent their daily limit today, so no run starts"""


class ResearchOff(Conflict):
    code = "research_off"
    """What the response says the refusal is, beside its text"""

    def __init__(self) -> None:
        """Says the run needs research, which the user switched off"""
        super().__init__(
            "Research is switched off, so I can't do this. You can turn it on in "
            "Capabilities."
        )
