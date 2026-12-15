from langchain_core.tools import ToolException

from src.agents.sothoth.untrusted import untrusted
from src.infrastructure.persistence import SourceRead


def numbered_lines(
    tool: str, read: SourceRead, start: int, page_chars: int, about: str
) -> str:
    """read's snapshot lines from start, numbered, at most page_chars characters, inside
    <tool untrusted>, after which lines they are, about and how to cite them"""
    lines = (read.text or "").split("\n")
    if start > len(lines):
        raise ToolException(f"{read.source_id} has only {len(lines)} lines")
    end = start
    shown = len(lines[start - 1])
    while end < len(lines) and shown + len(lines[end]) <= page_chars:
        shown += len(lines[end])
        end += 1
    rest = (
        f" Call {tool} again with start {end + 1} for the rest."
        if end < len(lines)
        else ""
    )
    return (
        f"Source {read.source_id}, lines {start} to {end} of {len(lines)}.{about} Cite "
        f"one line as [{read.source_id}:12] and several as [{read.source_id}:12-14]."
        f"{rest}\n"
        + untrusted(
            tool,
            f"Title: {read.title or 'none'}\nURL: {read.canonical_url}\n"
            + "\n".join(
                f"[{number}] {line}"
                if len(line) <= page_chars
                else f"[{number}] {line[:page_chars]} (cut: the line has {len(line)} "
                "characters)"
                for number, line in enumerate(lines[start - 1 : end], start=start)
            ),
        )
    )
