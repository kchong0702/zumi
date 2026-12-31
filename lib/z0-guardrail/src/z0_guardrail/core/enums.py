from enum import StrEnum


class Decision(StrEnum):
    allow = "allow"
    """The action may run"""

    deny = "deny"
    """The action must not run, unless the verdict has an approval and it is given"""
