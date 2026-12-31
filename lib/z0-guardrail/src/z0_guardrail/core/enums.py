from enum import StrEnum


class Origin(StrEnum):
    app = "app"
    """The app's own prompts and messages"""

    user = "user"
    """What the user typed, or asked the app to keep, such as a scheduled job"""

    ai = "ai"
    """What a model wrote, such as a report, a note or a memory"""

    outside = "outside"
    """Anything else, such as a web page, an email or a program's output"""


class Decision(StrEnum):
    allow = "allow"
    """The action may run"""

    deny = "deny"
    """The action must not run, unless the verdict has an approval and it is given"""
