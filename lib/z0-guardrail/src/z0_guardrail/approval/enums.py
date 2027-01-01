from enum import StrEnum


class Mode(StrEnum):
    ASK = "ask"
    """The user is asked before every action"""

    AUTO = "auto"
    """The checker decides which actions the user is asked about"""

    ALWAYS_APPROVE = "always_approve"
    """The checker asks only about high-risk actions the user didn't ask for"""


class Risk(StrEnum):
    LOW = "low"
    """Easily undone and seen by nobody but the user"""

    MEDIUM = "medium"
    """Reaches someone else or takes effort to undo, with little harm if it is wrong"""

    HIGH = "high"
    """Real harm if it is wrong"""


class RequestRelation(StrEnum):
    EXPLICIT = "explicit"
    """The user asked for just this action"""

    IMPLIED = "implied"
    """It is a natural step of what the user asked for"""

    NONE = "none"
    """The user didn't ask for it"""


class Outcome(StrEnum):
    DONE = "done"
    """It worked"""

    REFUSED = "the user said no"
    """The user was asked and turned it down"""

    UNKNOWN = "not done, or unknown"
    """It failed, or nobody can tell whether it happened"""

    UNFINISHED = "not finished"
    """It has no answer yet"""


class Reason(StrEnum):
    REQUESTED = "requested"
    """The user asked for it clearly enough for its risk in their mode"""

    ALWAYS_ALLOWED = "always_allowed"
    """The user always allows its tool"""

    ASK_MODE = "ask_mode"
    """The user's mode asks about every action"""

    ALWAYS_ASK = "always_ask"
    """The policy asks about its tool every time"""

    NOT_REQUESTED = "not_requested"
    """The user didn't ask for it clearly enough for its risk in their mode"""

    UNCHECKED = "unchecked"
    """The checker failed"""
