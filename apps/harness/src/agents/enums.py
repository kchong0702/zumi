from enum import StrEnum


class Mode(StrEnum):
    normal = "normal"
    """Zumi reads the message and may hand it to the research agent"""

    research = "research"
    """The research agent answers, picking quick or deep research"""

    deep_research = "deep_research"
    """The research agent answers and must research deeply"""
