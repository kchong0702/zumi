import asyncio
import re
from itertools import pairwise
from pathlib import Path
from typing import Any

import structlog
from ag_ui_langgraph import CustomEventNames
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import HumanMessage
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.sothoth.checks.citation_checker import (
    NOTICE,
    CitationChecker,
    ClaimFailure,
    log_checks,
    marked,
    marked_lines,
    notice,
    repair_prompt,
    unmarked,
)
from src.agents.sothoth.checks.evidence import returned_lines
from src.agents.sothoth.checks.repairs import sent_back
from src.agents.sothoth.middlewares.source_refresh_middleware import (
    SourceRefreshMiddleware,
)
from src.agents.sothoth.middlewares.sources_middleware import (
    list_cited_sources,
    turn_answer,
    without_source_list,
)
from src.agents.sothoth.state import Notes, SothothState, Wiki
from src.clients.errors import WikiAccessUnavailable
from src.core.config import CitationSettings
from src.infrastructure import log_check
from src.infrastructure.sources import SOURCES, Claim, SourceReader, claims, links
from src.infrastructure.wiki import (
    EditsClashed,
    PagesFailedChecks,
    WikiFailed,
    at_upstream,
    escaped,
    line_of,
    page_at_start,
    user_lines,
    written_pages,
)

NOTES_UNSAVED = "Your notes from this answer weren't saved:"
"""What heads the line the answer ends with when the run's wiki edits couldn't be
saved"""


_FLAG = re.compile(r"^> \[!warning\][^\n]*(?:\n>[^\n]*)*", re.MULTILINE)
"""An Obsidian warning callout, which flags a line the user wrote that a source
contradicts"""


def _unreturned(
    page: str, claim: Claim, returned: set[tuple[str, int]] | None
) -> list[ClaimFailure]:
    """Why claim, on page, fails when it is in a warning callout citing lines deep
    research's researchers didn't return, given those it did"""
    if returned is None or not any(
        flag.start() < claim.end <= flag.end() for flag in _FLAG.finditer(page)
    ):
        return []
    return [
        {
            "check": "researcher_lines",
            "reason": f"{citation.written} names lines no researcher returned: a "
            "> [!warning] callout cites only lines the researchers' findings give",
        }
        for citation in claim.citations
        if any(
            (citation.source_id, number) not in returned
            for number in range(citation.first, citation.last + 1)
        )
    ]


def noted(wiki: Path, pages: list[str], max_chars: int, shown: Notes) -> Notes:
    """Each of pages cut after each sentence and fenced code block, as shown holds it
    when its text is the same, each that doesn't fit in max_chars before it as None"""
    kept: Notes = {}
    size = 0
    for page in pages:
        text = (wiki / page).read_bytes().decode(errors="replace")
        fits = size + len(text) <= max_chars
        before = shown.get(page)
        kept[page] = (
            None
            if not fits
            else before
            if before is not None and "".join(before) == text
            else [
                text[start:end]
                for start, end in pairwise(
                    [0, *(claim.end for claim in claims(text)), len(text)]
                )
                if end > start
            ]
        )
        size += len(text) if fits else 0
    return kept


async def written(wiki: Wiki) -> list[str]:
    """The pages outside sources/ the run wrote to wiki that are still there"""
    return sorted(
        page
        for page in await written_pages(wiki["checkout"], wiki["settings"])
        if page.endswith(".md") and page.split("/")[0] != SOURCES
    )


async def preprocess(state: SothothState) -> dict[str, Any]:
    """Notes the message the agent starts on, adding the links in it, which the
    user gave, to those of the thread's earlier ones"""
    message = state["messages"][-1]
    return {
        "turn_message_id": message.id,
        "pasted_links": sorted(
            {
                *state.get("pasted_links", ()),
                *(links(message.text) if isinstance(message, HumanMessage) else ()),
            }
        ),
        "answered_in_code": False,
        "note_plans": {},
        "thread_tool_call_count": {},
        "repairs": 0,
    }


async def check_citations(
    state: SothothState,
    *,
    reader: SourceReader,
    checker: CitationChecker,
    wiki: Wiki | None,
    settings: CitationSettings,
    support_model: str | None,
) -> dict[str, Any] | None:
    """Checks the answer's claims and the pages' new or outdated ones, sending the
    agent back to fix failing ones while repairs are left, else marking them"""
    if state.get("answered_in_code") or (
        state.get("deep_research") and state.get("research_plan") is None
    ):
        return None
    answer = state["messages"][-1]
    text = unmarked(without_source_list(answer.text))
    if text.startswith(NOTICE):
        text = text.partition("\n\n")[2]
    found = await asyncio.to_thread(claims, text)
    older = {} if state.get("refresh") else await reader.older_snapshots()
    pages: dict[str, tuple[str, list[Claim]]] = {}
    if wiki is not None and not state.get("refresh"):
        for page in await written(wiki):
            before = {
                claim.text
                for claim in claims(
                    await page_at_start(wiki["checkout"], wiki["settings"], page)
                )
            }
            now = (
                (wiki["checkout"].path / page)
                .read_bytes()
                .decode(errors="surrogateescape")
            )
            pages[page] = (
                now,
                [
                    claim
                    for claim in claims(now)
                    if claim.text not in before
                    or any(cited.source_id in older for cited in claim.citations)
                ],
            )
    added = [
        (now, claim) for now, claims_added in pages.values() for claim in claims_added
    ]
    checked = await checker.check([*found, *(claim for _, claim in added)], older)
    returned = returned_lines(state)
    checked = [
        *checked[: len(found)],
        *(
            {
                **result,
                "failures": [
                    *result["failures"],
                    *_unreturned(now, claim, returned),
                ],
            }
            for result, (now, claim) in zip(checked[len(found) :], added, strict=True)
        ),
    ]
    fixable = [
        claim
        for claim in checked
        if any(failure["check"] != "support_unchecked" for failure in claim["failures"])
    ]
    repairs = state.get("repairs", 0)
    if fixable and repairs < settings.max_repairs:
        return {
            "messages": [
                sent_back(
                    repair_prompt(bool(state.get("deep_research"))).substitute(
                        failures="\n".join(
                            f"- {claim['claim']}\n  "
                            + "; ".join(
                                AGENT_TRUST.wrap_untrusted(
                                    "reason", failure["reason"], Origin.AI
                                )
                                if failure["check"] == "supported"
                                else failure["reason"]
                                for failure in claim["failures"]
                            )
                            for claim in fixable
                        ),
                        max_cited_lines=settings.max_cited_lines,
                    )
                )
            ],
            "repairs": repairs + 1,
        }
    log_checks(checked, support_model)
    failed = iter(bool(result["failures"]) for result in checked)
    failing = [claim for claim in found if next(failed)]
    listed = [claim.text for claim in failing]
    for page, (now, claims_added) in pages.items():
        marks = [claim for claim in claims_added if next(failed)]
        listed += [claim.text for claim in marks]
        if not marks or wiki is None:
            continue
        users = {
            number
            for number, _ in await user_lines(
                wiki["settings"], wiki["checkout"].path, page
            )
        }
        ours = [claim for claim in marks if line_of(now, claim.end) not in users]
        if ours:
            (wiki["checkout"].path / page).write_bytes(
                marked_lines(now, ours).encode(errors="surrogateescape")
            )
    shown = await asyncio.to_thread(lambda: notice(listed) + marked(text, failing))
    if shown == answer.text:
        return None
    return {"messages": [answer.model_copy(update={"content": shown})]}


async def postprocess(
    state: SothothState,
    *,
    reader: SourceReader,
    refresh: SourceRefreshMiddleware,
    wiki: Wiki | None,
    settings: CitationSettings,
) -> dict[str, Any]:
    """Saves the wiki, sending the agent back on failing or clashing pages while
    repairs are left, then marks cited reads, lists sources and sends the answer"""
    answer = state["messages"][-1]
    update: dict[str, Any] = {}
    saved = True
    await reader.keep_cited_snapshots()
    if wiki is not None:
        pages = await written(wiki)
        unsaved: Exception | None = None
        try:
            await wiki["save"]()
        except (PagesFailedChecks, EditsClashed) as failed:
            wiki["checkout"] = await at_upstream(wiki["checkout"], wiki["settings"])
            repairs = state.get("repairs", 0)
            if not state.get("refresh") and repairs < settings.max_repairs:
                return {
                    "messages": [
                        sent_back(
                            "None of your wiki edits were saved, because "
                            + (
                                "these pages fail checks:\n"
                                f"{AGENT_TRUST.wrap_untrusted('failures', str(failed), Origin.OUTSIDE)}\nFix the "
                                "pages"
                                if isinstance(failed, PagesFailedChecks)
                                else "other edits changed the same lines "
                                "of these pages while you edited them: "
                                f"{', '.join(map(escaped, failed.pages))}. Read "
                                "each of them again and write your edits into "
                                "it as it is now"
                            )
                            + ", then end with your whole answer again, since "
                            "only your last message is kept as it."
                        )
                    ],
                    "repairs": repairs + 1,
                }
            log_check("wiki_checks", False, str(failed), None)
            unsaved = (
                WikiFailed("The run's wiki edits kept failing checks")
                if isinstance(failed, PagesFailedChecks)
                else failed
            )
        except (WikiFailed, WikiAccessUnavailable) as failed:
            unsaved = failed
        if unsaved is None:
            log_check(
                "wiki_checks",
                True,
                f"Saved after {state.get('repairs', 0)} repairs",
                None,
            )
            notes = await asyncio.to_thread(
                noted,
                wiki["checkout"].path,
                pages,
                wiki["settings"].notes_max_chars,
                state.get("notes", {}),
            )
            update = {"notes": notes, "saved_notes": notes}
        else:
            structlog.stdlib.get_logger().warning(
                "the run's wiki edits were not saved", exc_info=unsaved
            )
            saved = False
            update = {"notes": state.get("saved_notes", {})}
            answer = answer.model_copy(
                update={"content": f"{answer.text}\n\n{NOTES_UNSAVED} {unsaved}"}
            )
    answer = await refresh.finish(state, answer, saved)
    await reader.mark_cited("" if state.get("refresh") else turn_answer(state))
    answer = answer.model_copy(
        update={"content": await list_cited_sources(reader, answer.text)}
    )
    if answer.text:
        await adispatch_custom_event(
            CustomEventNames.ManuallyEmitMessage,
            {"message_id": answer.id, "message": answer.text},
        )
    return {**update, "messages": [answer]}
