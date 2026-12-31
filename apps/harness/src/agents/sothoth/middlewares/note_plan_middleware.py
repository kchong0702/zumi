import asyncio
import operator
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, NotRequired, TypedDict, override

from deepagents.backends.utils import validate_path
from langchain.agents.middleware import AgentMiddleware, AgentState, ToolCallRequest
from langchain.tools import ToolRuntime
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool, ToolException
from langgraph.runtime import Runtime
from langgraph.types import Command, Overwrite
from pydantic import BaseModel, ConfigDict, Field, field_validator
from z0_guardrail import untrusted

from src.agents.sothoth.checks.repairs import repairing
from src.agents.sothoth.middlewares.deep_research import DeepResearchState
from src.agents.sothoth.tools.write_note_section import write_note_section
from src.core.config import WikiSettings
from src.core.wiki import wiki_writable
from src.infrastructure.sources import (
    Claim,
    SourceReader,
    claims,
    fenced,
    video_part_citations,
)

_CITING = re.compile(r"src_[0-9a-f]{12}(?::[0-9]+(?:-[0-9]+)?)?", re.IGNORECASE)
"""A source id, with the lines it cites when it has them"""

_FLAG = re.compile(r"^> \[!warning\][^\n]*(?:\n>[^\n]*)*", re.MULTILINE)
"""An Obsidian warning callout, which flags a line the user wrote that a source
contradicts"""

_SECTION = re.compile(r"^ {0,3}##[ \t].*$", re.MULTILINE)
"""A section's heading line"""

EVIDENCE = r"^src_[0-9a-f]{12}:[0-9]+(?:-[0-9]+)?$"
"""Snapshot lines a note rests on: src_<id>:<start>-<end>, or src_<id>:<line>"""


class PlannedSection(TypedDict):
    heading: str
    """The section's heading"""

    brief: str
    """What the section says, and the wiki pages it links"""

    evidence: list[str]
    """The snapshot lines it rests on, each src_<id>:<start>-<end>"""


class NotePlan(TypedDict):
    title: str
    """The page's title, its first line when the plan creates it"""

    sections: list[PlannedSection]
    """The sections to add to the page, in order"""

    written: list[str]
    """The headings of the sections written, in the plan's order"""


def _merged(
    plans: dict[str, NotePlan], update: dict[str, NotePlan]
) -> dict[str, NotePlan]:
    """plans with update's plans in place of theirs"""
    return {**plans, **update}


class FoundLinesState(AgentState):
    found_lines: Annotated[NotRequired[list[str]], operator.add]
    """The snapshot lines deep research's researchers returned in their findings,
    each src_<id>:<start>-<end>"""


class NotePlanState(DeepResearchState, FoundLinesState):
    note_plans: Annotated[NotRequired[dict[str, NotePlan]], _merged]
    """The plan of each wiki page this research call writes, by its path from the
    wiki's root"""

    refresh: NotRequired[str | None]
    """The source a refresh run refreshes, by its id, none in a research call"""


class _SectionArgs(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    heading: str = Field(min_length=1, pattern=r"^[^\r\n]+$")
    """The section's heading, one line, such as How a pod starts"""

    brief: str = Field(min_length=1)
    """What the section says, in a sentence or two, and the wiki pages it links, such
    as [[k8s/pods]]"""

    evidence: list[Annotated[str, Field(pattern=EVIDENCE)]] = Field(min_length=1)
    """The snapshot lines this research read that the section rests on, each as
    src_7f3a9c2e81b4:12-14, or src_7f3a9c2e81b4:12 for one line"""


class _PlanArgs(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    path: str
    """The page's path from the wiki's root, such as k8s/pods.md"""

    title: str = Field(min_length=1, pattern=r"^[^\r\n]+$")
    """The page's title, which starts a new page"""

    sections: list[_SectionArgs] = Field(min_length=1)
    """The sections to write, in order"""

    @field_validator("path")
    @classmethod
    def _a_page_path(cls, path: str) -> str:
        """Refuses a path that isn't the path from the wiki's root of a markdown page
        the research agent may write, or that holds a control character"""
        if (
            not path.endswith(".md")
            or re.search(r"[\x00-\x1f\x7f-\x9f]", path)
            or not wiki_writable(path)
        ):
            raise ValueError(
                "The path must be a markdown page's path from the wiki's root that you "
                "may write, in a subject folder, outside sources/ and dot folders, with "
                "no control characters, such as k8s/pods.md"
            )
        return path


class _WriteArgs(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    path: str
    """The page's path from the wiki's root, as its plan gives it"""

    heading: str
    """The heading of the plan's next section"""


def _span(item: str) -> tuple[str, int, int]:
    """The snapshot id and first and last line of item, src_<id>:<start>-<end> or
    src_<id>:<line>"""
    source_id, numbers = item.split(":")
    first, _, last = numbers.partition("-")
    return source_id, int(first), int(last or first)


def evidence_lines(
    evidence: list[str], snapshots: dict[str, list[str]]
) -> dict[tuple[str, int], str] | None:
    """Each line evidence names, by its snapshot id and number, in order and once; none
    when a snapshot isn't in snapshots or a line isn't in its snapshot"""
    lines: dict[tuple[str, int], str] = {}
    for item in evidence:
        source_id, first, last = _span(item)
        snapshot = snapshots.get(source_id)
        if snapshot is None or not 1 <= first <= last <= len(snapshot):
            return None
        for number in range(first, last + 1):
            lines[(source_id, number)] = snapshot[number - 1]
    return lines


def _plan_problems(
    sections: list[_SectionArgs],
    snapshots: dict[str, list[str]],
    max_chars: int,
    found: list[str] | None,
) -> list[str]:
    """Why sections can't be planned on snapshots, the lines of each snapshot this
    research read by its id: a heading two sections share, a source this research didn't
    read, a line range outside its snapshot or, when found holds the lines deep
    research's researchers returned, outside found, or a section resting on more than
    max_chars characters"""
    returned = (
        None
        if found is None
        else {
            (source_id, number)
            for source_id, first, last in map(_span, found)
            for number in range(first, last + 1)
        }
    )
    problems = []
    headings = [section.heading for section in sections]
    for heading in dict.fromkeys(headings):
        if headings.count(heading) > 1:
            problems.append(f"Two sections are headed {heading!r}: give each its own.")
    for section in sections:
        for item in section.evidence:
            source_id, first, last = _span(item)
            snapshot = snapshots.get(source_id)
            if snapshot is None:
                problems.append(
                    f"{item}: {source_id} isn't a snapshot this research read. Read it "
                    "with fetch_source or reuse_source first."
                )
            elif first > last:
                problems.append(f"{item}: the range ends before it starts.")
            elif not 1 <= first <= last <= len(snapshot):
                problems.append(
                    f"{item}: {source_id} has lines 1 to {len(snapshot)} only."
                )
            elif returned is not None and any(
                (source_id, number) not in returned for number in range(first, last + 1)
            ):
                problems.append(
                    f"{item}: no researcher returned these lines. Plan the note only "
                    "on the lines the researchers' findings give."
                )
        lines = evidence_lines(section.evidence, snapshots)
        size = 0 if lines is None else sum(len(line) for line in lines.values())
        if size > max_chars:
            problems.append(
                f"Section {section.heading!r} rests on {size} characters of lines, more "
                f"than the {max_chars} one section may: give it fewer lines, or split it."
            )
    return problems


def _section_span(page: str, heading: str) -> tuple[int, int] | None:
    """Where the section of page headed heading, outside fenced code, starts and where
    the heading after it of its level or above starts, or the page ends; none when page
    has no such section"""
    blocks = fenced(page)
    starts = [
        match
        for match in re.finditer(r"^#{1,2}[ \t].*$", page, re.MULTILINE)
        if not any(first <= match.start() < last for first, last in blocks)
    ]
    for index, match in enumerate(starts):
        if match[0].rstrip() == f"## {heading}":
            return match.start(), (
                starts[index + 1].start() if index + 1 < len(starts) else len(page)
            )
    return None


def _write_section(page: Path, title: str, heading: str, text: str) -> None:
    """Writes text under heading into page as it is now, in place of the section page
    has under heading or after what it holds, a new page starting with title"""
    note = page.read_text() if page.is_file() else f"# {title}\n"
    section = f"## {heading}\n\n{text}\n"
    span = _section_span(note, heading)
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"{note.rstrip()}\n\n{section}"
        if span is None
        else note[: span[0]]
        + section
        + ("" if span[1] == len(note) else f"\n{note[span[1] :]}")
    )


def _text_problems(
    found: list[Claim],
    blocks: list[tuple[int, int]],
    lines: dict[tuple[str, int], str],
    heading: str,
    max_cited_lines: int,
) -> list[str]:
    """Why the writer's claims, found in a text whose fenced code blocks span blocks,
    can't go on the page as the section headed heading, which rests on lines: a claim
    outside fenced code that cites no line, a source id written outside a citation,
    and a citation that names no line, more than max_cited_lines lines, or a line
    outside lines"""
    problems = []
    for claim in found:
        if not claim.citations and not any(
            first < claim.end <= last for first, last in blocks
        ):
            problems.append(f"{claim.text!r} cites no line.")
        problems.extend(
            f"{stray} isn't written as [src_<id>:<line>] or [src_<id>:<first>-<last>]."
            for stray in claim.stray_ids
        )
        for citation in claim.citations:
            if citation.first < 1 or citation.last < citation.first:
                problems.append(
                    f"{citation.written} names no line: lines count from 1, and a "
                    "range ends after it starts."
                )
            elif citation.last - citation.first >= max_cited_lines:
                problems.append(
                    f"{citation.written} names {citation.last - citation.first + 1} "
                    f"lines, more than {max_cited_lines}."
                )
            elif any(
                (citation.source_id, number) not in lines
                for number in range(citation.first, citation.last + 1)
            ):
                problems.append(
                    f"{citation.written} names lines outside the plan of {heading!r}."
                )
    return problems


def _cited(text: str) -> Counter[str]:
    """How often text writes each source id, with the lines it cites, outside the
    citation that ends a video part's quote, which the save checks against the
    transcript, and outside a warning callout flagging a line the user wrote"""
    return Counter(_CITING.findall(text)) - Counter(
        _CITING.findall("\n".join([*video_part_citations(text), *_FLAG.findall(text)]))
    )


class NotePlanMiddleware(AgentMiddleware[NotePlanState]):
    state_schema = NotePlanState

    def __init__(
        self,
        reader: SourceReader,
        wiki: Path,
        writer: Callable[[], BaseChatModel],
        settings: WikiSettings,
        max_cited_lines: int,
    ) -> None:
        """Has the agent plan each wiki page it writes in the checkout at wiki, each
        section on lines of snapshots reader holds, and has a new chat model from writer
        write it a section at a time, citing at most max_cited_lines lines at once;
        refuses write_file on a page"""
        super().__init__()
        self._reader = reader
        """Reads and records the run's sources"""

        self._wiki = wiki
        """The run's checkout of the user's wiki"""

        self._writer = writer
        """Makes the chat model that writes a section"""

        self._settings = settings
        """The wiki's settings, which bound the characters a section's lines hold, the
        writer's failures on a section and the page so far it is given"""

        self._max_cited_lines = max_cited_lines
        """Most lines one citation may name"""

        self._writing: set[str] = set()
        """The pages a section is being written into"""

        self._failures: dict[str, Counter[str]] = {}
        """How often the writer failed each section of each page's plan"""

        self.tools = [
            StructuredTool.from_function(
                coroutine=self._plan,
                name="plan_note",
                description="Saves the plan of a wiki page you write: its title and "
                "its sections in order, each with the snapshot lines it rests on. "
                "Call it before write_section; a new plan for a page replaces its old "
                "one, a section whose heading the page has replaces that section, and "
                "the others go after what the page holds",
                infer_schema=False,
                args_schema=_PlanArgs,
                handle_tool_error=True,
            ),
            StructuredTool.from_function(
                coroutine=self._write,
                name="write_section",
                description="Has the writer write the next section of a planned page "
                "from only the lines its plan gives it and the page so far, and puts it "
                "on the page in place of the section with its heading, or after what "
                "the page holds",
                infer_schema=False,
                args_schema=_WriteArgs,
                handle_tool_error=True,
            ),
        ]

    async def _plan(
        self,
        path: str,
        title: str,
        sections: list[_SectionArgs],
        runtime: ToolRuntime,
    ) -> Command:
        """plan_note, which fails with what is wrong when the plan can't be written,
        and in deep research rests only on the lines its researchers returned"""
        state = runtime.state
        problems = _plan_problems(
            sections,
            await self._reader.snapshots(),
            self._settings.max_section_chars,
            state.get("found_lines", [])
            if state.get("deep_research") and state.get("research_plan") is not None
            else None,
        )
        if problems:
            raise ToolException(
                "The plan wasn't saved:\n"
                + "\n".join(f"- {problem}" for problem in problems)
            )
        exists = await asyncio.to_thread((self._wiki / path).is_file)
        self._failures.pop(path, None)
        return Command(
            update={
                "note_plans": {
                    path: NotePlan(
                        title=title,
                        sections=[
                            PlannedSection(**section.model_dump())
                            for section in sections
                        ],
                        written=[],
                    )
                },
                "messages": [
                    ToolMessage(
                        f"Saved the plan of /wiki/{path}."
                        + (
                            " The page exists: a section whose heading it has replaces "
                            "that section, and the others go after what it holds."
                            if exists
                            else ""
                        )
                        + f" Write them in order with write_section, starting with "
                        f"{sections[0].heading!r}.",
                        tool_call_id=runtime.tool_call_id,
                    )
                ],
            }
        )

    async def _write(self, path: str, heading: str, runtime: ToolRuntime) -> Command:
        """write_section, which fails with why when the section can't be written"""
        plan = runtime.state.get("note_plans", {}).get(path)
        if plan is None:
            raise ToolException(
                f"/wiki/{path} has no plan in this research. Plan it with plan_note "
                "first."
            )
        headings = [section["heading"] for section in plan["sections"]]
        if heading not in headings:
            raise ToolException(
                f"{heading!r} isn't a section of the plan of /wiki/{path}, whose "
                f"sections are {', '.join(map(repr, headings))}. Write one of them, or "
                "plan the page again with it."
            )
        if heading in plan["written"]:
            raise ToolException(
                f"{heading!r} is written. Change its sentences with edit_file."
            )
        done = len(plan["written"])
        if headings.index(heading) > done:
            raise ToolException(
                f"Write the sections in the plan's order: the next is {headings[done]!r}."
            )
        failures = self._failures.setdefault(path, Counter())
        if failures[heading] >= self._settings.max_section_failures:
            raise ToolException(
                f"The writer failed {heading!r} {failures[heading]} times, the most one "
                "section may. Plan the page again with this section on other lines or "
                "another brief, or without it."
            )
        if path in self._writing:
            raise ToolException(
                f"A section of /wiki/{path} is being written. Write one at a time."
            )
        self._writing.add(path)
        try:
            section = plan["sections"][done]
            lines = evidence_lines(
                section["evidence"],
                await self._reader.snapshots(),
            )
            if lines is None:
                raise ToolException(
                    f"The lines {heading!r} rests on are no longer this research's. "
                    "Read them again and plan the page again."
                )
            page = self._wiki / path
            note = (
                await asyncio.to_thread(page.read_text)
                if await asyncio.to_thread(page.is_file)
                else f"# {plan['title']}\n"
            )
            span = _section_span(note, heading)
            text = await write_note_section(
                self._writer,
                "\n".join(
                    [
                        f"# {plan['title']}",
                        *(
                            f"{number}. {planned['heading']}: {planned['brief']}"
                            for number, planned in enumerate(plan["sections"], 1)
                        ),
                    ]
                ),
                heading,
                section["brief"],
                (note if span is None else note[: span[0]])[
                    -self._settings.writer_note_chars :
                ],
                [
                    (source_id, number, line)
                    for (source_id, number), line in lines.items()
                ],
                self._max_cited_lines,
            )
            if text is None:
                failures[heading] += 1
                raise ToolException(
                    f"The writer failed to write {heading!r}, so nothing was added. "
                    "Call write_section again to retry."
                )
            problems = _text_problems(
                await asyncio.to_thread(claims, text),
                fenced(text),
                lines,
                heading,
                self._max_cited_lines,
            )
            if problems:
                failures[heading] += 1
                raise ToolException(
                    f"The writer's text for {heading!r} wasn't added:\n"
                    + "".join(f"- {problem}\n" for problem in problems)
                    + "Call write_section again to retry."
                )
            await asyncio.to_thread(_write_section, page, plan["title"], heading, text)
        finally:
            self._writing.discard(path)
        rest = (
            f" Next: {headings[done + 1]!r}."
            if done + 1 < len(headings)
            else " Every section of the plan is written."
        )
        return Command(
            update={
                "note_plans": {
                    path: NotePlan(
                        title=plan["title"],
                        sections=plan["sections"],
                        written=[*plan["written"], heading],
                    )
                },
                "messages": [
                    ToolMessage(
                        f"Added {heading!r}, section {done + 1} of {len(headings)}, to "
                        f"/wiki/{path}.{rest}\n" + untrusted("write_section", text),
                        tool_call_id=runtime.tool_call_id,
                    )
                ],
            }
        )

    @override
    async def abefore_agent(
        self, state: NotePlanState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with no plans, unless it was sent back to fix its
        work"""
        return None if repairing(state) else {"note_plans": Overwrite({})}

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Refuses write_file on a markdown page in the wiki and, but in a refresh run,
        which recites its pages, edit_file that adds a citation or a section to one, or
        a warning callout citing a line this research didn't read, and calls any other
        tool"""
        name = request.tool_call["name"]
        args = request.tool_call["args"]
        if name not in ("write_file", "edit_file"):
            return await handler(request)
        try:
            path = validate_path(args.get("file_path", ""))
        except ValueError:
            return await handler(request)
        if not path.startswith("/wiki/") or not path.lower().endswith(".md"):
            return await handler(request)
        if name == "write_file":
            refusal = (
                "write_file doesn't write wiki pages. Plan the page with plan_note, "
                "then write each of its sections in order with write_section."
            )
        elif request.state.get("refresh") is not None:
            return await handler(request)
        else:
            old = args.get("old_string", "")
            new = args.get("new_string", "")
            if not isinstance(old, str) or not isinstance(new, str):
                return await handler(request)
            cited = _cited(new) - _cited(old)
            flagged = Counter(_CITING.findall("\n".join(_FLAG.findall(new)))) - Counter(
                _CITING.findall("\n".join(_FLAG.findall(old)))
            )
            snapshots = await self._reader.snapshots() if flagged else {}
            returned = (
                {
                    (source_id, number)
                    for source_id, first, last in map(
                        _span, request.state.get("found_lines", [])
                    )
                    for number in range(first, last + 1)
                }
                if request.state.get("deep_research")
                and request.state.get("research_plan") is not None
                else None
            )
            unread = [
                item
                for item in flagged
                if ":" not in item
                or (lines := evidence_lines([item], snapshots)) is None
                or (returned is not None and not lines.keys() <= returned)
            ]
            headings = Counter(_SECTION.findall(new)) - Counter(_SECTION.findall(old))
            if cited:
                refusal = (
                    "edit_file doesn't add citations to a wiki page: "
                    f"{', '.join(cited)}. Every citation on a page comes from a "
                    "section write_section wrote: plan it with plan_note, or keep the "
                    "citations the edit replaces."
                )
            elif unread:
                refusal = (
                    "A > [!warning] callout cites only lines of snapshots this "
                    "research read, and in deep research only lines its "
                    "researchers returned, and these name other lines: "
                    f"{', '.join(unread)}."
                )
            elif headings:
                refusal = (
                    "edit_file doesn't add a section to a wiki page: "
                    f"{', '.join(map(repr, headings))}. Plan it with plan_note and "
                    "write it with write_section."
                )
            else:
                return await handler(request)
        return ToolMessage(
            refusal,
            tool_call_id=request.tool_call["id"],
            name=name,
            status="error",
        )
