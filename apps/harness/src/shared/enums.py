from enum import StrEnum


class Author(StrEnum):
    agent = "agent"
    """An agent, on its own"""

    user = "user"
    """The user"""


class BackgroundWork(StrEnum):
    source_refresh = "source_refresh"
    """The research agent's runs that refresh the sources the user's notes cite"""
