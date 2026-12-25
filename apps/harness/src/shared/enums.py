from enum import StrEnum


class Author(StrEnum):
    agent = "agent"
    """An agent, on its own"""

    user = "user"
    """The user"""
