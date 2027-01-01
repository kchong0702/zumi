from enum import StrEnum


class Mode(StrEnum):
    ask = "ask"
    """The user is asked before every action"""

    auto = "auto"
    """The checker decides which actions the user is asked about"""

    always_approve = "always_approve"
    """The checker asks only about high-risk actions the user didn't ask for"""


class Risk(StrEnum):
    low = "low"
    """Easily undone and seen by nobody but the user"""

    medium = "medium"
    """Reaches someone else or takes effort to undo, with little harm if it is wrong"""

    high = "high"
    """Real harm if it is wrong"""


class Asked(StrEnum):
    exactly = "exactly"
    """The user asked for just this action"""

    follows = "follows"
    """It is a natural step of what the user asked for"""

    no = "no"
    """The user didn't ask for it"""


class Reason(StrEnum):
    asked_for = "asked_for"
    """The user asked for it clearly enough for its risk in their mode"""

    always_allowed = "always_allowed"
    """The user always allows its tool"""

    ask_mode = "ask_mode"
    """The user's mode asks about every action"""

    always_ask = "always_ask"
    """The policy asks about its tool every time"""

    not_asked_for = "not_asked_for"
    """The user didn't ask for it clearly enough for its risk in their mode"""

    unchecked = "unchecked"
    """The checker failed"""
