from enum import StrEnum


class Decision(StrEnum):
    ALLOW = "allow"
    """The action may run"""

    DENY = "deny"
    """The action must not run, unless the verdict has an approval and it is given"""
