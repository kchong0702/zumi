from enum import StrEnum


class ApprovalMode(StrEnum):
    auto = "auto"
    """The user is asked only before an action that matters"""

    manual = "manual"
    """The user is asked before every action that changes something"""


class ApprovalStatus(StrEnum):
    waiting = "waiting"
    """The action waits for the user"""

    allowed = "allowed"
    """The user allowed the action, as shown or edited"""

    auto = "auto"
    """The action ran without asking, since the user had already said yes to it"""

    always = "always"
    """The action ran without asking, since the user always allows its tool"""

    denied = "denied"
    """The user said no"""

    replaced = "replaced"
    """The user sent a new message instead of answering"""

    expired = "expired"
    """Nobody answered in time"""
