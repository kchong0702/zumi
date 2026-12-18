from enum import StrEnum


class CheckMethod(StrEnum):
    pinned = "pinned"
    """The address names a version that never changes: an arXiv paper's version or a
    GitHub file at a commit"""

    text = "text"
    """The source was read again and its text's hash compared"""
