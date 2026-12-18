import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from functools import cache
from pathlib import Path
from string import Template
from typing import Any, NotRequired, TypedDict, override

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
    hook_config,
)
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.prompt import read_prompt
from src.agents.sothoth.untrusted import untrusted
from src.core.config import SourceRefreshSettings, WikiSettings
from src.infrastructure.persistence import (
    SourceCheckStatus,
    SourceFinder,
    count_refresh_tokens,
    create_or_update_source_check,
    get_kept_source,
    get_run_user_id,
    get_source_check,
)
from src.infrastructure.sources import (
    OUTDATED,
    SOURCES,
    SourceReader,
    SourceUnreadable,
    claims,
    moved_citations,
    next_check,
    outdated_claims,
)
from src.infrastructure.wiki import user_lines


class RefreshOutcome(StrEnum):
    missing = "missing"
    """The ledger keeps no text of the snapshot, so it can't be refreshed"""

    no_wiki = "no_wiki"
    """The run has no wiki, so no note can be refreshed"""

    unreadable = "unreadable"
    """The source couldn't be read again"""

    unchanged = "unchanged"
    """The source still has the snapshot's text"""

    moved = "moved"
    """Every citation of the snapshot whose lines the source still has moved to the new
    snapshot, and no claim was left"""

    over_budget = "over_budget"
    """Claims were left, and the user's refresh runs used today's model budget, so they
    wait for tomorrow"""

    repairing = "repairing"
    """Claims were left, which the model fixes"""


class Leftover(TypedDict):
    page: str
    """The page, by its path from the wiki's root"""

    claim: str
    """The claim that still cites the old snapshot"""


class SourceRefresh(TypedDict):
    outcome: RefreshOutcome
    """What the refresh found and did"""

    old: str
    """The snapshot refreshed"""

    new: str | None
    """The snapshot the source's text is now, when it was read"""

    leftovers: list[Leftover]
    """The claims whose cited lines the source no longer has word for word"""

    user_pages: list[str]
    """The pages citing the snapshot with lines the user wrote, where nothing moves"""

    repairs: int
    """How many times the model was sent back to fix the claims still citing the
    snapshot on pages the run may change"""

    spent: int
    """The tokens this research call's model calls read and wrote"""


class SourceRefreshState(AgentState):
    refresh: NotRequired[str | None]
    """The snapshot a refresh run refreshes, from the run's forwardedProps"""

    source_refresh: NotRequired[SourceRefresh | None]
    """What this research call's refresh found and did, none before it ran"""


@cache
def _repair_prompt() -> Template:
    """What the model is told about the claims a changed source left"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


@cache
def _resend_prompt() -> Template:
    """What the model is told when it ends with claims still citing the old snapshot"""
    return Template(
        read_prompt(Path(__file__).with_name("source_refresh_middleware_resend.md"))
    )


def _citing_pages(wiki: Path, source_id: str) -> list[str]:
    """The markdown pages of the wiki outside its sources folder and hidden folders that
    cite source_id, by their path from the wiki's root"""
    return sorted(
        page.relative_to(wiki).as_posix()
        for page in wiki.rglob("*.md")
        if (parts := page.relative_to(wiki).parts)[0] != SOURCES
        and not any(part.startswith(".") for part in parts)
        and page.is_file()
        and source_id in page.read_bytes().decode(errors="replace")
    )


def _answer(refreshed: SourceRefresh, reason: str) -> str:
    """The run's answer, written in code, for a refresh the model doesn't finish"""
    old, new = refreshed["old"], refreshed["new"]
    kept = (
        f", but pages with lines you wrote still cite {old}, since their lines stay "
        "as they are"
        if refreshed["user_pages"]
        else ""
    )
    match refreshed["outcome"]:
        case RefreshOutcome.missing:
            return f"No text of {old} is kept, so it can't be refreshed."
        case RefreshOutcome.no_wiki:
            return f"This run has no wiki, so no note citing {old} was refreshed."
        case RefreshOutcome.unreadable:
            return f"The source of {old} couldn't be read again: {reason}"
        case RefreshOutcome.unchanged:
            return f"The source of {old} still has its text, so no note changed."
        case RefreshOutcome.moved:
            return (
                f"The source of {old} changed to {new}. Every claim the notes cite it "
                f"for is still in it word for word, so each now cites {new}{kept}."
            )
        case _:
            return (
                f"The source of {old} changed to {new}. Claims it still holds word for "
                f"word now cite {new}{kept}. Today's model budget for refreshing notes "
                "is used up, so these claims still cite the old text, highlighted as "
                f"{OUTDATED} on pages without lines you wrote, and are fixed in "
                "tomorrow's refresh:\n"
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
        engine: AsyncEngine,
        run_id: str,
        wiki_settings: WikiSettings,
        wiki: Path | None,
        notes: Callable[[Mapping[str, Any], set[str]], Awaitable[dict[str, Any]]]
        | None,
        settings: SourceRefreshSettings,
    ) -> None:
        """In a refresh run, reads the refreshed snapshot's source again with reader
        into the wiki, moves the citations it still supports there and hands the model
        the claims it left while the user's daily budget lasts, else ends the run in
        code"""
        super().__init__()
        self._reader = reader
        """Reads the source again in the research call"""
        self._engine = engine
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

    async def _record(
        self, refreshed: SourceRefresh, status: SourceCheckStatus
    ) -> None:
        """Records status as the last check of the refreshed snapshot, due again at the
        next midnight UTC when it is changed"""
        user_id = await get_run_user_id(self._engine, self._run_id)
        if user_id is None:
            return
        check = next_check(
            await get_source_check(self._engine, user_id, refreshed["old"]),
            user_id,
            refreshed["old"],
            status,
            refreshed["new"],
            self._settings,
        )
        if status == SourceCheckStatus.changed:
            check = check.model_copy(
                update={
                    "next_check_at": datetime.combine(
                        check.checked_at.date() + timedelta(days=1), time(), UTC
                    )
                }
            )
        await create_or_update_source_check(self._engine, check)

    async def _over_budget(self, spent: int) -> bool:
        """Whether the user's refresh runs since midnight UTC, with spent tokens of this
        one, used the day's model budget"""
        return (
            await count_refresh_tokens(
                self._engine,
                self._run_id,
                datetime.combine(datetime.now(UTC).date(), time(), UTC),
            )
            + spent
            >= self._settings.daily_repair_tokens
        )

    async def _citing(self, old_id: str) -> tuple[list[Leftover], list[Leftover]]:
        """The claims of the wiki's pages that cite old_id, on the pages the run may
        change and on the pages with lines the user wrote"""
        own: list[Leftover] = []
        users: list[Leftover] = []
        if self._wiki is None:
            return own, users
        for page in await asyncio.to_thread(_citing_pages, self._wiki, old_id):
            text = (self._wiki / page).read_bytes().decode(errors="replace")
            found = [
                Leftover(page=page, claim=claim.text)
                for claim in await asyncio.to_thread(claims, text)
                if any(cited.source_id == old_id for cited in claim.citations)
            ]
            if await user_lines(self._wiki_settings, self._wiki, page):
                users.extend(found)
            else:
                own.extend(found)
        return own, users

    async def _mark(self, old_id: str, leftovers: list[Leftover]) -> None:
        """Highlights as outdated each claim citing old_id on the pages of
        leftovers"""
        if self._wiki is None:
            return
        for page in dict.fromkeys(leftover["page"] for leftover in leftovers):
            path = self._wiki / page
            text = path.read_bytes().decode(errors="surrogateescape")
            path.write_bytes(
                (await asyncio.to_thread(outdated_claims, text, old_id)).encode(
                    errors="surrogateescape"
                )
            )

    async def _refresh(
        self, state: SourceRefreshState, old_id: str
    ) -> tuple[SourceRefresh, dict[str, Any], str]:
        """What refreshing old_id found and did, the update that shows its pages in the
        notes as they were before, and why the source couldn't be read"""
        refreshed = SourceRefresh(
            outcome=RefreshOutcome.missing,
            old=old_id,
            new=None,
            leftovers=[],
            user_pages=[],
            repairs=0,
            spent=0,
        )
        user_id = await get_run_user_id(self._engine, self._run_id)
        old = (
            None
            if user_id is None
            else await get_kept_source(self._engine, user_id, old_id)
        )
        if old is None or old.text is None:
            return refreshed, {}, ""
        if self._wiki is None:
            return {**refreshed, "outcome": RefreshOutcome.no_wiki}, {}, ""
        try:
            new = await self._reader.read(
                old.address, old.found_by == SourceFinder.user
            )
        except SourceUnreadable as error:
            return {**refreshed, "outcome": RefreshOutcome.unreadable}, {}, str(error)
        refreshed["new"] = new.snapshot_id
        if new.snapshot_id == old_id or new.text is None:
            return {**refreshed, "outcome": RefreshOutcome.unchanged}, {}, ""
        pages = await asyncio.to_thread(_citing_pages, self._wiki, old_id)
        notes = {} if self._notes is None else await self._notes(state, set(pages))
        for page in pages:
            path = self._wiki / page
            text = path.read_bytes().decode(errors="surrogateescape")
            moved = moved_citations(
                text,
                old_id,
                old.text.split("\n"),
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
                if any(cited.source_id == old_id for cited in claim.citations)
            )
        if not refreshed["leftovers"]:
            return {**refreshed, "outcome": RefreshOutcome.moved}, notes, ""
        if await self._over_budget(0):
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
        """In a refresh run, refreshes its snapshot before the first model call, and
        ends the run with an answer written in code unless claims are left to fix
        within the day's budget, which it checks again before each later model call"""
        old_id = state.get("refresh")
        if old_id is None:
            return None
        repairing = state.get("source_refresh")
        if repairing is not None:
            if repairing["outcome"] != RefreshOutcome.repairing or not (
                await self._over_budget(repairing["spent"])
            ):
                return None
            own, _ = await self._citing(old_id)
            await self._mark(old_id, own)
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
        refreshed, notes, reason = await self._refresh(state, old_id)
        if refreshed["outcome"] == RefreshOutcome.unreadable:
            await self._record(refreshed, SourceCheckStatus.unreadable)
        if refreshed["outcome"] == RefreshOutcome.unchanged:
            await self._record(refreshed, SourceCheckStatus.unchanged)
        if refreshed["outcome"] == RefreshOutcome.over_budget:
            await self._mark(
                old_id,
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
            old=refreshed["old"],
            new=refreshed["new"],
            outdated=OUTDATED,
            leftovers=untrusted(
                "leftovers",
                "\n".join(
                    f"- {leftover['page']}: {leftover['claim']}"
                    for leftover in refreshed["leftovers"]
                ),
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
        """Adds the model call's tokens to the refresh run's, and when the model ends
        with claims still citing the old snapshot on pages the run may change, sends it
        back with them at most max_repairs times, then highlights them as outdated"""
        refreshed = state.get("source_refresh")
        last = state["messages"][-1]
        if (
            refreshed is None
            or refreshed["outcome"] != RefreshOutcome.repairing
            or not isinstance(last, AIMessage)
        ):
            return None
        usage = last.usage_metadata
        refreshed = {
            **refreshed,
            "spent": refreshed["spent"]
            + (0 if usage is None else usage["input_tokens"] + usage["output_tokens"]),
        }
        if last.tool_calls:
            return {"source_refresh": refreshed}
        own, _ = await self._citing(refreshed["old"])
        if not own:
            return {"source_refresh": refreshed}
        if refreshed["repairs"] >= self._settings.max_repairs:
            await self._mark(refreshed["old"], own)
            return {"source_refresh": refreshed}
        return {
            "source_refresh": {**refreshed, "repairs": refreshed["repairs"] + 1},
            "messages": [
                HumanMessage(
                    _resend_prompt().substitute(
                        old=refreshed["old"],
                        new=refreshed["new"],
                        max_repairs=self._settings.max_repairs,
                        outdated=OUTDATED,
                        remaining=untrusted(
                            "remaining",
                            "\n".join(
                                f"- {leftover['page']}: {leftover['claim']}"
                                for leftover in own
                            ),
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
        """Once the wiki is saved, records the snapshot as refreshed when no page cites
        it any more, as outdated when only pages with lines the user wrote do, listing
        their claims after the answer, else as changed and due at the next midnight
        UTC; records nothing when the save failed, so the snapshot stays due"""
        refreshed = state.get("source_refresh")
        if (
            state.get("wiki_unsaved")
            or refreshed is None
            or refreshed["outcome"]
            not in (
                RefreshOutcome.moved,
                RefreshOutcome.over_budget,
                RefreshOutcome.repairing,
            )
        ):
            return None
        own, users = await self._citing(refreshed["old"])
        await self._record(
            refreshed,
            SourceCheckStatus.changed
            if refreshed["outcome"] == RefreshOutcome.over_budget or own
            else SourceCheckStatus.outdated
            if users
            else SourceCheckStatus.refreshed,
        )
        answer = state["messages"][-1]
        if not users or not isinstance(answer, AIMessage):
            return None
        return {
            "messages": [
                answer.model_copy(
                    update={
                        "content": f"{answer.text}\n\nThese claims, on pages with "
                        f"lines you wrote, still cite {refreshed['old']}, and stay as "
                        "you wrote them:\n"
                        + "".join(
                            f"\n- {claim['page']}: {claim['claim']}" for claim in users
                        )
                    }
                )
            ]
        }
