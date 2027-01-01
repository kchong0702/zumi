from enum import StrEnum


class Origin(StrEnum):
    APP = "app"
    """The app's own prompts and messages"""

    USER = "user"
    """What the user typed, or asked the app to keep, such as a scheduled job"""

    AI = "ai"
    """What a model wrote, such as a report, a note or a memory"""

    OUTSIDE = "outside"
    """Anything else, such as a web page, an email or a program's output"""


class Decision(StrEnum):
    ALLOW = "allow"
    """The action may run"""

    DENY = "deny"
    """The action must not run, unless the verdict has an approval and it is given"""
