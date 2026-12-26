from enum import StrEnum


class BackgroundWork(StrEnum):
    source_refresh = "source_refresh"
    """The research agent's runs that refresh the sources the user's notes cite"""
