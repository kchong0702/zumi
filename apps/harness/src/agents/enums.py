from enum import StrEnum


class Mode(StrEnum):
    normal = "normal"
    """Zumi reads the message and may hand it to the research agent"""

    research = "research"
    """The research agent answers with quick research"""

    deep_research = "deep_research"
    """The research agent answers with deep research"""
