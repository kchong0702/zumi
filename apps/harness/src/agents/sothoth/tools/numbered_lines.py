from langchain_core.tools import ToolException
from z0_guardrail import AGENT_TRUST, Origin

from src.features.sources.schemas import PageNote, SourceRead
from src.infrastructure.sources import line_ranges, page_end


def _page_list(
    tool: str,
    read: SourceRead,
    lines: list[str],
    page_chars: int,
    listed_pages: int,
    about: str,
) -> str:
    """read's first listed_pages pages, each its line range and note, inside <tool
    untrusted>, after how to open one and how to cite"""
    pages = read.page_notes or tuple(
        PageNote(start=start, end=end, note=None)
        for start, end in line_ranges(lines, page_chars)
    )
    return (
        f"Source {read.snapshot_id}, {len(lines)} lines, "
        f"{sum(len(line) for line in lines)} characters, in {len(pages)} pages.{about} "
        "Each page is listed with a note a model wrote on it, which you can't cite, or "
        "with (no note) when it has none. Open a page by calling "
        f"{tool} again with its first line as start, and find lines on a term or a "
        "name with search_source, in pages with no note too."
        + (
            f" Only the first {listed_pages} pages are listed: the rest start at line "
            f"{pages[listed_pages].start}."
            if len(pages) > listed_pages
            else ""
        )
        + f" Cite one line as [{read.snapshot_id}:12] and several as "
        f"[{read.snapshot_id}:12-14].\n"
        + AGENT_TRUST.wrap_untrusted(
            tool,
            f"Title: {read.title or 'none'}\nURL: {read.normalized_address}\n"
            + "\n".join(
                f"Lines {page.start} to {page.end}: {page.note or '(no note)'}"
                for page in pages[:listed_pages]
            ),
            Origin.OUTSIDE,
        )
    )


def numbered_lines(
    tool: str,
    read: SourceRead,
    start: int | None,
    page_chars: int,
    listed_pages: int,
    about: str,
) -> str:
    """read's lines from start, numbered, at most page_chars characters, in <tool
    untrusted>; with no start, the whole snapshot if it fits a page, else its pages"""
    lines = (read.text or "").split("\n")
    if start is None and page_end(lines, 1, page_chars) < len(lines):
        return _page_list(tool, read, lines, page_chars, listed_pages, about)
    start = start or 1
    if start > len(lines):
        raise ToolException(f"{read.snapshot_id} has only {len(lines)} lines")
    end = page_end(lines, start, page_chars)
    rest = (
        f" Call {tool} again with start {end + 1} for the rest."
        if end < len(lines)
        else ""
    )
    return (
        f"Source {read.snapshot_id}, lines {start} to {end} of {len(lines)}.{about} Cite "
        f"one line as [{read.snapshot_id}:12] and several as [{read.snapshot_id}:12-14]."
        f"{rest}\n"
        + AGENT_TRUST.wrap_untrusted(
            tool,
            f"Title: {read.title or 'none'}\nURL: {read.normalized_address}\n"
            + "\n".join(
                f"[{number}] {line}"
                if len(line) <= page_chars
                else f"[{number}] {line[:page_chars]} (cut: the line has {len(line)} "
                "characters)"
                for number, line in enumerate(lines[start - 1 : end], start=start)
            ),
            Origin.OUTSIDE,
        )
    )
