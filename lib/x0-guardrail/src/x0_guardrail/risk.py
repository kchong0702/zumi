from enum import StrEnum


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


RUNS = {
    Risk.low: {Asked.exactly, Asked.follows},
    Risk.medium: {Asked.exactly, Asked.follows},
    Risk.high: {Asked.exactly},
}
"""How clearly the user must have asked for an action of each risk for it to run
without asking them"""


def runs(risk: Risk, asked: Asked) -> bool:
    """Whether an action runs without asking the user"""
    return asked in RUNS[risk]
