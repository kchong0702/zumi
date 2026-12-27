from enum import StrEnum


class ThreadKind(StrEnum):
    general = "general"
    """The user's one lifelong chat with Zumi"""

    note = "note"
    """The user's one chat with the research agent about a wiki folder, its subject"""

    research = "research"
    """One deep research job of the research agent, a new thread each time"""

    background = "background"
    """The user's one hidden thread for each work done without them, its subject"""


class MessageRole(StrEnum):
    user = "user"
    """The user's text"""

    assistant = "assistant"
    """The agent's final answer"""
