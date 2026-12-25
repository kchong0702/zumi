from enum import StrEnum


class SourceKind(StrEnum):
    page = "page"
    """A web page, its text read by trafilatura"""

    pdf = "pdf"
    """A PDF, read by Docling in the run's sandbox"""

    transcript = "transcript"
    """A video's captions, one line each with its time"""

    code = "code"
    """A code or plain text file, one line each"""

    snippet = "snippet"
    """A search result's text, which counts as read but partial and has no snapshot"""

    image = "image"
    """An image saved into the wiki from an image library, with no text"""


class SourceFinder(StrEnum):
    user = "user"
    """The user, by pasting the source's link or uploading it"""

    agent = "agent"
    """The research agent, by searching or reading on its own"""


class ResearchSourceCheckStatus(StrEnum):
    unchanged = "unchanged"
    """The last check found the newest version's text; the next waits twice as long"""

    changed = "changed"
    """The last check found other text, which it added as a new version"""

    unreadable = "unreadable"
    """The last check couldn't read the source; the next waits as long as the last"""
