import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, time
from decimal import Decimal
from enum import StrEnum
from functools import cache
from pathlib import Path
from string import Template
from typing import Any, NotRequired, TypedDict, override
from uuid import UUID

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
    hook_config,
)
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.prompt import read_prompt
from src.core.config import SourceRefreshSettings, WikiSettings
from src.features.sources.domain import OUTDATED, moved_citations, outdated_claims
from src.features.sources.repository import (
    count_refresh_tokens,
    delete_run_outdated_citation,
    get_kept_source,
    get_run_user_id,
    list_older_texts,
    uncite_reads,
)
from src.infrastructure.sources import (
    SOURCES,
    SourceReader,
    SourceUnreadable,
    cited,
    claims,
)
from src.infrastructure.wiki import user_lines
from src.shared.author.enums import Author


class RefreshOutcome(StrEnum):
    missing = "missing"
    """The user read no text of the source, so it can't be refreshed"""

    no_wiki = "no_wiki"
    """The run has no wiki, so no note can be refreshed"""

    unreadable = "unreadable"
    """The source couldn't be read again"""

    unchanged = "unchanged"
    """No older version of the source has other text than it has now"""

    moved = "moved"
    """Every citation of an older snapshot whose lines the source still has moved to
    the new snapshot, and no claim was left"""

    over_budget = "over_budget"
    """Claims were left, and the user's refresh runs used today's model budget or this
    one reached the user's cost limit for one run, so they wait for a later refresh"""

    repairing = "repairing"
    """Claims were left, which the model fixes"""


class Leftover(TypedDict):
    page: str
    """The page, by its path from the wiki's root"""

    claim: str
    """The claim that still cites an old snapshot"""


class SourceRefresh(TypedDict):
    outcome: RefreshOutcome
    """What the refresh found and did"""

    source: str
    """The source refreshed, by its id"""

    old: list[str]
    """The snapshots of the source's older versions with other text, refreshed"""

    new: str | None
    """The snapshot the source's text is now, when it was read"""

    leftovers: list[Leftover]
    """The claims whose cited lines the source no longer has word for word"""

    user_pages: list[str]
    """The pages citing an old snapshot with lines the user wrote, where nothing
    moves"""

    repairs: int
    """How many times the model was sent back to fix the claims still citing an old
    snapshot on pages the run may change"""


class SourceRefreshState(AgentState):
    refresh: NotRequired[str | None]
    """The source a refresh run refreshes, by its id, from the run's forwardedProps"""

    source_refresh: NotRequired[SourceRefresh | None]
    """What this research call's refresh found and did, none before it ran"""


@cache
def _repair_prompt() -> Template:
    """What the model is told about the claims a changed source left"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


@cache
def _resend_prompt() -> Template:
    """What the model is told when it ends with claims still citing an old snapshot"""
    return Template(
        read_prompt(Path(__file__).with_name("source_refresh_middleware_resend.md"))
    )


def _citing_pages(wiki: Path, snapshot_ids: list[str]) -> list[str]:
    """The markdown pages of the wiki outside its sources folder and hidden folders that
    cite any of snapshot_ids, by their path from the wiki's root"""
    return sorted(
        page.relative_to(wiki).as_posix()
        for page in wiki.rglob("*.md")
        if (parts := page.relative_to(wiki).parts)[0] != SOURCES
        and not any(part.startswith(".") for part in parts)
        and page.is_file()
        and any(
            snapshot_id in page.read_bytes().decode(errors="replace")
            for snapshot_id in snapshot_ids
        )
    )


def _answer(refreshed: SourceRefresh, reason: str) -> str:
    """The run's answer, written in code, for a refresh the model doesn't finish"""
    old, new = ", ".join(refreshed["old"]), refreshed["new"]
    kept = (
        f", but pages with lines you wrote still cite {old}, since their lines stay "
        "as they are"
        if refreshed["user_pages"]
        else ""
    )
    match refreshed["outcome"]:
        case RefreshOutcome.missing:
            return "You read no text of this source, so it can't be refreshed."
        case RefreshOutcome.no_wiki:
            return "This run has no wiki, so no note was refreshed."
        case RefreshOutcome.unreadable:
            return f"The source couldn't be read again: {reason}"
        case RefreshOutcome.unchanged:
            return (
                "The source has no older version with other text, so no note changed."
            )
        case RefreshOutcome.moved:
            return (
                f"The source of {old} changed to {new}. Every claim the notes cite it "
                f"for is still in it word for word, so each now cites {new}{kept}."
            )
        case _:
            return (
                f"The source of {old} changed to {new}. Claims it still holds word for "
                f"word now cite {new}{kept}. Today's model budget for refreshing notes "
                "or your cost limit for one run is used up, so these claims still cite "
                f"the old text, highlighted as {OUTDATED} on pages without lines you "
                "wrote, and wait for a later refresh:\n"
                + "".join(
                    f"\n- {leftover['page']}: {leftover['claim']}"
                    for leftover in refreshed["leftovers"]
                )
            )


class SourceRefreshMiddleware(AgentMiddleware[SourceRefreshState]):
    state_schema = SourceRefreshState

    def __init__(
        self,
        reader: SourceReader,
        sessions: async_sessionmaker[AsyncSession],
        run_id: UUID,
        wiki_settings: WikiSettings,
        wiki: Path | None,
        notes: Callable[[Mapping[str, Any], set[str]], Awaitable[dict[str, Any]]]
        | None,
        settings: SourceRefreshSettings,
        currency: str,
        run_limit: float,
        run_spent: Callable[[], Awaitable[Decimal]],
    ) -> None:
        """In a refresh run, reads the refreshed snapshot's source again with reader
        into the wiki, moves the citations it still supports there and hands the model
        the claims it left while the user's daily budget lasts and the run's cost, what
        run_spent says, is under run_limit, else ends the run in code"""
        super().__init__()
        self._reader = reader
        """Reads the source again in the research call"""
        self._sessions = sessions
        """The harness's database, which holds the ledger and the checks"""
        self._run_id = run_id
        """The refresh run"""
        self._wiki_settings = wiki_settings
        """How git runs on the wiki"""
        self._wiki = wiki
        """The run's checkout of the user's wiki, none without one"""
        self._notes = notes
        """The update that shows pages in the notes as they are now, none without a
        wiki"""
        self._settings = settings
        """How often sources are checked and the daily repair budget"""
        self._currency = currency
        """The currency the calls that count are paid in"""
        self._run_limit = run_limit
        """The user's cost limit for one run"""
        self._run_spent = run_spent
        """What the run cost so far"""

    async def _over_budget(self) -> bool:
        """Whether this run reached the user's cost limit for one run, or the user's
        refresh runs since midnight UTC, this one included, used the day's model
        budget"""
        if await self._run_spent() >= self._run_limit:
            return True
        return (
            await count_refresh_tokens(
                self._sessions,
                self._run_id,
                datetime.combine(datetime.now(UTC).date(), time(), UTC),
                self._currency,
            )
            >= self._settings.daily_repair_tokens
        )

    async def _citing(
        self, old_ids: list[str]
    ) -> tuple[list[Leftover], list[Leftover]]:
        """The claims of the wiki's pages that cite any of old_ids, on the pages the run
        may change and on the pages with lines the user wrote"""
        own: list[Leftover] = []
        users: list[Leftover] = []
        if self._wiki is None:
            return own, users
        for page in await asyncio.to_thread(_citing_pages, self._wiki, old_ids):
            text = (self._wiki / page).read_bytes().decode(errors="replace")
            found = [
                Leftover(page=page, claim=claim.text)
                for claim in await asyncio.to_thread(claims, text)
                if any(cited.source_id in old_ids for cited in claim.citations)
            ]
            if await user_lines(self._wiki_settings, self._wiki, page):
                users.extend(found)
            else:
                own.extend(found)
        return own, users

    async def _mark(self, old_ids: list[str], leftovers: list[Leftover]) -> None:
        """Highlights as outdated each claim citing any of old_ids on the pages of
        leftovers"""
        if self._wiki is None:
            return
        for page in dict.fromkeys(leftover["page"] for leftover in leftovers):
            path = self._wiki / page
            text = path.read_bytes().decode(errors="surrogateescape")
            path.write_bytes(
                (await asyncio.to_thread(outdated_claims, text, old_ids)).encode(
                    errors="surrogateescape"
                )
            )

    async def _refresh(
        self, state: SourceRefreshState, source_id: UUID
    ) -> tuple[SourceRefresh, dict[str, Any], str]:
        """What refreshing source_id found and did, the update that shows its pages in
        the notes as they were before, and why the source couldn't be read"""
        refreshed = SourceRefresh(
            outcome=RefreshOutcome.missing,
            source=str(source_id),
            old=[],
            new=None,
            leftovers=[],
            user_pages=[],
            repairs=0,
        )
        user_id = await get_run_user_id(self._sessions, self._run_id)
        kept = (
            None
            if user_id is None
            else await get_kept_source(self._sessions, user_id, source_id)
        )
        if kept is None:
            return refreshed, {}, ""
        if self._wiki is None:
            return {**refreshed, "outcome": RefreshOutcome.no_wiki}, {}, ""
        try:
            new = await self._reader.read(kept.address, kept.found_by == Author.user)
        except SourceUnreadable as error:
            return {**refreshed, "outcome": RefreshOutcome.unreadable}, {}, str(error)
        older = await list_older_texts(self._sessions, new)
        refreshed["old"] = list(older)
        refreshed["new"] = new.snapshot_id
        if not older or new.text is None:
            return {**refreshed, "outcome": RefreshOutcome.unchanged}, {}, ""
        pages = await asyncio.to_thread(_citing_pages, self._wiki, refreshed["old"])
        notes = {} if self._notes is None else await self._notes(state, set(pages))
        for page in pages:
            path = self._wiki / page
            moved = path.read_bytes().decode(errors="surrogateescape")
            for old_id, old_text in older.items():
                moved = moved_citations(
                    moved,
                    old_id,
                    old_text.split("\n"),
                    new.snapshot_id,
                    new.text.split("\n"),
                )
            if await user_lines(self._wiki_settings, self._wiki, page):
                refreshed["user_pages"].append(page)
            else:
                path.write_bytes(moved.encode(errors="surrogateescape"))
            shown = moved.encode(errors="surrogateescape").decode(errors="replace")
            refreshed["leftovers"].extend(
                Leftover(page=page, claim=claim.text)
                for claim in await asyncio.to_thread(claims, shown)
                if any(cited.source_id in older for cited in claim.citations)
            )
        if not refreshed["leftovers"]:
            return {**refreshed, "outcome": RefreshOutcome.moved}, notes, ""
        if await self._over_budget():
            return {**refreshed, "outcome": RefreshOutcome.over_budget}, notes, ""
        return {**refreshed, "outcome": RefreshOutcome.repairing}, notes, ""

    @override
    async def abefore_agent(
        self, state: SourceRefreshState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with no refresh done"""
        return {"source_refresh": None}

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_model(
        self, state: SourceRefreshState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """In a refresh run, refreshes its source before the first model call, and ends
        the run with an answer written in code unless claims are left to fix within the
        day's budget and the run's cost limit, which it checks again before each later
        model call"""
        source_id = state.get("refresh")
        if source_id is None:
            return None
        repairing = state.get("source_refresh")
        if repairing is not None:
            if repairing["outcome"] != RefreshOutcome.repairing or not (
                await self._over_budget()
            ):
                return None
            own, _ = await self._citing(repairing["old"])
            await self._mark(repairing["old"], own)
            stopped: SourceRefresh = {
                **repairing,
                "outcome": RefreshOutcome.over_budget,
                "leftovers": [
                    *own,
                    *(
                        leftover
                        for leftover in repairing["leftovers"]
                        if leftover["page"] in repairing["user_pages"]
                    ),
                ],
            }
            return {
                "source_refresh": stopped,
                "messages": [AIMessage(_answer(stopped, ""))],
                "answered_in_code": True,
                "jump_to": "end",
            }
        refreshed, notes, reason = await self._refresh(state, UUID(source_id))
        if refreshed["outcome"] == RefreshOutcome.over_budget:
            await self._mark(
                refreshed["old"],
                [
                    leftover
                    for leftover in refreshed["leftovers"]
                    if leftover["page"] not in refreshed["user_pages"]
                ],
            )
        if refreshed["outcome"] == RefreshOutcome.repairing:
            return {"source_refresh": refreshed, **notes}
        return {
            "source_refresh": refreshed,
            **notes,
            "messages": [AIMessage(_answer(refreshed, reason))],
            "answered_in_code": True,
            "jump_to": "end",
        }

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Hands the model the claims the refresh left to fix"""
        refreshed = request.state.get("source_refresh")
        if refreshed is None or refreshed["outcome"] != RefreshOutcome.repairing:
            return await handler(request)
        prompt = _repair_prompt().substitute(
            old=", ".join(refreshed["old"]),
            new=refreshed["new"],
            outdated=OUTDATED,
            leftovers=AGENT_TRUST.wrap(
                "leftovers",
                "\n".join(
                    f"- {leftover['page']}: {leftover['claim']}"
                    for leftover in refreshed["leftovers"]
                ),
                Origin.ai,
            ),
        )
        return await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        {"type": "text", "text": f"\n\n{prompt}"},
                    ]
                )
            )
        )

    @override
    @hook_config(can_jump_to=["model"])
    async def aafter_model(
        self, state: SourceRefreshState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """When the model ends with claims still citing an old snapshot on pages the
        run may change, sends it back with them at most max_repairs times, then
        highlights them as outdated"""
        refreshed = state.get("source_refresh")
        last = state["messages"][-1]
        if (
            refreshed is None
            or refreshed["outcome"] != RefreshOutcome.repairing
            or not isinstance(last, AIMessage)
            or last.tool_calls
        ):
            return None
        own, _ = await self._citing(refreshed["old"])
        if not own:
            return None
        if refreshed["repairs"] >= self._settings.max_repairs:
            await self._mark(refreshed["old"], own)
            return None
        return {
            "source_refresh": {**refreshed, "repairs": refreshed["repairs"] + 1},
            "messages": [
                HumanMessage(
                    _resend_prompt().substitute(
                        old=", ".join(refreshed["old"]),
                        new=refreshed["new"],
                        max_repairs=self._settings.max_repairs,
                        max_refresh_retries=self._settings.max_refresh_retries,
                        outdated=OUTDATED,
                        remaining=AGENT_TRUST.wrap(
                            "remaining",
                            "\n".join(
                                f"- {leftover['page']}: {leftover['claim']}"
                                for leftover in own
                            ),
                            Origin.ai,
                        ),
                    )
                )
            ],
            "jump_to": "model",
        }

    @override
    async def aafter_agent(
        self, state: SourceRefreshState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Marks uncited the user's reads of the source no saved page cites, deletes the
        user's outdated citation of it when the run finished the refresh, and lists the
        claims still citing an old snapshot on pages with lines the user wrote"""
        refreshed = state.get("source_refresh")
        if refreshed is None or refreshed["outcome"] not in (
            RefreshOutcome.unchanged,
            RefreshOutcome.moved,
            RefreshOutcome.over_budget,
            RefreshOutcome.repairing,
        ):
            return None
        if not state.get("wiki_unsaved"):
            await uncite_reads(
                self._sessions,
                self._run_id,
                UUID(refreshed["source"]),
                await asyncio.to_thread(cited, self._wiki, ""),
            )
        unchanged = refreshed["outcome"] == RefreshOutcome.unchanged
        own, users = (
            ([], [])
            if unchanged or state.get("wiki_unsaved")
            else await self._citing(refreshed["old"])
        )
        if unchanged or not (
            state.get("wiki_unsaved")
            or refreshed["outcome"] == RefreshOutcome.over_budget
            or own
        ):
            await delete_run_outdated_citation(
                self._sessions, self._run_id, UUID(refreshed["source"])
            )
        answer = state["messages"][-1]
        if not users or not isinstance(answer, AIMessage):
            return None
        return {
            "messages": [
                answer.model_copy(
                    update={
                        "content": f"{answer.text}\n\nThese claims, on pages with "
                        f"lines you wrote, still cite {', '.join(refreshed['old'])}, and stay as "
                        "you wrote them:\n"
                        + "".join(
                            f"\n- {claim['page']}: {claim['claim']}" for claim in users
                        )
                    }
                )
            ]
        }
