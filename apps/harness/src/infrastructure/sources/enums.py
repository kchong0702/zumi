from enum import StrEnum


class CheckMethod(StrEnum):
    pinned = "pinned"
    """The address names a version that never changes: an arXiv paper's version or a
    GitHub file at a commit"""

    not_modified = "not_modified"
    """The server answered 304 Not Modified to the cited read's ETag or
    Last-Modified"""

    same_file = "same_file"
    """The server sent the same raw file the cited text was read from, whatever
    extracts its text now"""

    text = "text"
    """The source was read again and its text's hash compared"""
