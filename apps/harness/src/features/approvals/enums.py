from enum import StrEnum


class ApprovalStatus(StrEnum):
    waiting = "waiting"
    """The action waits for the user"""

    allowed = "allowed"
    """The user allowed the action, as shown or edited"""

    auto = "auto"
    """The action ran without asking, by the checker's verdict or the user's mode"""

    always = "always"
    """The action ran without asking, since the user always allows its tool"""

    denied = "denied"
    """The user said no"""

    replaced = "replaced"
    """The user sent a new message instead of answering"""

    expired = "expired"
    """Nobody answered in time"""
