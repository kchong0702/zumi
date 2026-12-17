import shutil
import subprocess
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.sothoth.wiki_middleware import NOTES_UNSAVED
from src.app.container import sothoth as sothoth_container
from src.clients.zumi_api import RunTokenAuth, WikiAccess
from src.core.config import WikiSettings, get_settings
from src.infrastructure.persistence import list_due_sources
from src.infrastructure.sources.lines import snapshot_text, source_id, text_sha256
from src.infrastructure.sources.pages import page_lines
from src.infrastructure.wiki import open_checkout, save_checkout
from tests.agents.sothoth.test_wiki import (
    WikiApi,
    _call,
    _landed,
    _no_redo,
    _open,
    _zumi_api,
    browser,
    wiki_api,
    wiki_repo,
)
from tests.agents.zumi.test_zumi import _ActingChatModel
from tests.conftest import DATABASE_URL, USER, ScriptedChatModel
from tests.infrastructure.sources.test_refresh import NEW, OLD, Site, _cite
from tests.infrastructure.sources.test_reuse import _run_of

__all__ = ["browser", "wiki_api", "wiki_repo"]

NEW_ID = source_id(
    text_sha256(
        snapshot_text(page_lines(NEW, "https://example.org/pods", 10_000).lines)
    )
)
"""The id NEW's text gets"""

LATER = datetime.now(UTC) + timedelta(days=3650)
"""A time every check recorded now is due by"""

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
    pytest.mark.parametrize("wiki_repo", ["bare repo"], indirect=True),
]


def _serve(monkeypatch: pytest.MonkeyPatch, page: bytes) -> None:
    monkeypatch.setattr(
        sothoth_container,
        "PublicTransport",
        lambda: httpx.MockTransport(Site(page)),
    )


async def _seed_note(access: WikiAccess, wiki: WikiSettings, note: str) -> None:
    async def granted() -> WikiAccess:
        return access

    async with open_checkout(wiki, granted) as checkout:
        (checkout.path / "k8s").mkdir()
        (checkout.path / "k8s/pods.md").write_text(note)
        await save_checkout(checkout, wiki, granted, _no_redo, (), "seed")


async def _cited(
    engine: AsyncEngine, database: Engine, access: WikiAccess, wiki: WikiSettings
) -> str:
    old = await _cite(engine, _run_of(database, USER), Site(OLD))
    await _seed_note(
        access,
        wiki,
        f"# Pods\n\nPods run containers [{old}:1]. They share a network [{old}:2].\n",
    )
    return old


def _push_as_user(repo: str, clone: Path, note: str) -> None:
    subprocess.run(["git", "clone", "--quiet", repo, str(clone)], check=True)
    (clone / "pods.md").write_text(note)
    for args in (
        ("add", "pods.md"),
        (
            "-c",
            "user.name=Ada",
            "-c",
            "user.email=ada@zumi.invalid",
            "commit",
            "-qm",
            ".",
        ),
        ("push", "--quiet", "origin", "HEAD:main"),
    ):
        subprocess.run(["git", "-C", str(clone), *args], check=True)


def _check(database: Engine, source_id: str) -> tuple[str, str | None, datetime]:
    with database.connect() as connection:
        found = connection.execute(
            text(
                "SELECT status, changed_to, next_check_at FROM source_checks "
                "WHERE source_id = :id"
            ),
            {"id": source_id},
        ).one()
    return found.status, found.changed_to, found.next_check_at


async def _refresh(
    run_id: str, model: ScriptedChatModel, browser, wiki: WikiSettings, old: str
) -> dict:
    async with _open(
        RunTokenAuth(_zumi_api(), run_id, UUID(USER), registered=True),
        model,
        browser,
        wiki,
        run_id=run_id,
    ) as graph:
        return await graph.ainvoke(
            {"messages": [HumanMessage("Refresh the notes")], "refresh": old},
            {"configurable": {"thread_id": "refresh"}},
        )


async def test_a_changed_source_moves_its_exact_sentences_and_sends_the_rest_to_repair(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cited(engine, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    new = NEW_ID
    model = ScriptedChatModel(
        replies=[
            _call(
                "edit_file",
                "call-1",
                file_path="/wiki/k8s/pods.md",
                old_string=f"They share a network [{old}:2].",
                new_string=f"Each has one IP address [{new}:2].",
            ),
            AIMessage(f"On k8s/pods.md, a pod has one IP address [{new}:2]."),
        ]
    )

    state = await _refresh(run_id, model, browser, wiki, old)

    assert state["source_refresh"]["outcome"] == "repairing"
    assert state["source_refresh"]["leftovers"] == [
        {"page": "k8s/pods.md", "claim": f"They share a network [{old}:2]."}
    ]
    assert f"They share a network [{old}:2]." in model.requests[0][0].text
    landed = (_landed(wiki_api.access, tmp_path) / "k8s/pods.md").read_text()
    assert landed == (
        f"# Pods\n\nPods run containers [{new}:1]. Each has one IP address [{new}:2].\n"
    )
    assert _check(database, old)[:2] == ("refreshed", new)
    assert "".join(state["saved_notes"]["k8s/pods.md"]) == landed


async def test_over_the_daily_budget_the_rest_waits_for_tomorrow_without_a_model(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("ZUMI_HARNESS_SOURCE_REFRESH__DAILY_REPAIR_TOKENS", "0")
    get_settings.cache_clear()
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cited(engine, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    model = ScriptedChatModel(replies=[])

    state = await _refresh(run_id, model, browser, wiki, old)

    new = NEW_ID
    assert model.requests == []
    assert state["source_refresh"]["outcome"] == "over_budget"
    assert f"They share a network [{old}:2]." in state["messages"][-1].text
    landed = (_landed(wiki_api.access, tmp_path) / "k8s/pods.md").read_text()
    assert landed == (
        f"# Pods\n\nPods run containers [{new}:1]. "
        f"==[outdated] They share a network [{old}:2].==\n"
    )
    status, changed_to, next_check_at = _check(database, old)
    assert (status, changed_to) == ("changed", new)
    assert next_check_at == datetime.combine(
        datetime.now(UTC).date() + timedelta(days=1), time(), UTC
    )


async def test_an_unchanged_source_doubles_its_wait_without_a_model(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cited(engine, database, wiki_api.access, wiki)
    _serve(monkeypatch, OLD)
    model = ScriptedChatModel(replies=[])

    state = await _refresh(run_id, model, browser, wiki, old)

    assert model.requests == []
    assert state["source_refresh"]["outcome"] == "unchanged"
    status, _, next_check_at = _check(database, old)
    assert status == "unchanged"
    assert next_check_at - datetime.now(UTC) > timedelta(days=13)


async def test_a_page_the_user_wrote_in_keeps_its_lines_and_only_changed_claims_are_left(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("ZUMI_HARNESS_SOURCE_REFRESH__DAILY_REPAIR_TOKENS", "0")
    get_settings.cache_clear()
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cite(engine, _run_of(database, USER), Site(OLD))
    note = f"# Pods\n\nPods run containers [{old}:1]. They share a network [{old}:2].\n"
    _push_as_user(wiki_api.access.repo_url, tmp_path / "user", note)
    _serve(monkeypatch, NEW)

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, old)

    assert state["source_refresh"]["leftovers"] == [
        {"page": "pods.md", "claim": f"They share a network [{old}:2]."}
    ]
    assert (_landed(wiki_api.access, tmp_path) / "pods.md").read_text() == note
    assert f"pages with lines you wrote still cite {old}" in state["messages"][-1].text


async def test_a_moved_answer_mentions_the_users_lines_only_when_a_page_has_them(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cite(engine, _run_of(database, USER), Site(OLD))
    await _seed_note(
        wiki_api.access, wiki, f"# Pods\n\nPods run containers [{old}:1].\n"
    )
    _serve(monkeypatch, NEW)

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, old)

    assert state["source_refresh"]["outcome"] == "moved"
    assert "lines you wrote" not in state["messages"][-1].text


def _tomorrow() -> datetime:
    return datetime.combine(datetime.now(UTC).date() + timedelta(days=1), time(), UTC)


async def _due(engine: AsyncEngine) -> list[str]:
    due = await list_due_sources(engine, UUID(USER), timedelta(days=7), LATER, 100)
    return [source.source_id for source in due]


async def test_a_repair_that_leaves_a_claim_is_sent_back_then_marked_and_stays_due(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cited(engine, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    sent_back = get_settings().source_refresh.max_repairs
    model = ScriptedChatModel(
        replies=[AIMessage("Nothing to change.") for _ in range(sent_back + 2)]
    )

    state = await _refresh(run_id, model, browser, wiki, old)

    new = NEW_ID
    assert len(model.requests) == 1 + sent_back
    assert all(
        f"k8s/pods.md: They share a network [{old}:2]." in request[-1].text
        for request in model.requests[1:]
    )
    landed = (_landed(wiki_api.access, tmp_path) / "k8s/pods.md").read_text()
    assert landed == (
        f"# Pods\n\nPods run containers [{new}:1]. "
        f"==[outdated] They share a network [{old}:2].==\n"
    )
    assert _check(database, old) == ("changed", new, _tomorrow())
    assert old in await _due(engine)
    assert "".join(state["saved_notes"]["k8s/pods.md"]) == landed


async def test_a_repair_sent_back_that_then_fixes_the_claim_is_refreshed(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cited(engine, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    new = NEW_ID
    model = ScriptedChatModel(
        replies=[
            AIMessage("Nothing to change."),
            _call(
                "edit_file",
                "call-1",
                file_path="/wiki/k8s/pods.md",
                old_string=f"They share a network [{old}:2].",
                new_string=f"Each has one IP address [{new}:2].",
            ),
            AIMessage(f"On k8s/pods.md, a pod has one IP address [{new}:2]."),
        ]
    )

    await _refresh(run_id, model, browser, wiki, old)

    assert len(model.requests) == 3
    assert _check(database, old)[:2] == ("refreshed", new)
    assert old not in await _due(engine)


async def test_a_refresh_whose_save_fails_records_nothing_so_the_snapshot_stays_due(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cited(engine, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    new = NEW_ID
    model = _ActingChatModel(
        replies=[
            _call(
                "edit_file",
                "call-1",
                file_path="/wiki/k8s/pods.md",
                old_string=f"They share a network [{old}:2].",
                new_string=f"Each has one IP address [{new}:2].",
            ),
            AIMessage(f"On k8s/pods.md, a pod has one IP address [{new}:2]."),
        ],
        act=lambda: shutil.rmtree(wiki_api.access.repo_url, ignore_errors=True),
    )

    state = await _refresh(run_id, model, browser, wiki, old)

    assert f"\n\n{NOTES_UNSAVED} " in state["messages"][-1].text
    assert old in await _due(engine)


async def test_a_page_the_user_wrote_in_keeps_the_old_snapshot_checked_and_listed(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cite(engine, _run_of(database, USER), Site(OLD))
    note = f"# Pods\n\nPods run containers [{old}:1].\n"
    _push_as_user(wiki_api.access.repo_url, tmp_path / "user", note)
    _serve(monkeypatch, NEW)

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, old)

    assert state["source_refresh"]["outcome"] == "moved"
    assert (_landed(wiki_api.access, tmp_path) / "pods.md").read_text() == note
    assert f"- pods.md: Pods run containers [{old}:1]." in state["messages"][-1].text
    status, changed_to, next_check_at = _check(database, old)
    assert (status, changed_to) == ("outdated", NEW_ID)
    assert next_check_at > datetime.now(UTC)
    assert old in await _due(engine)


async def test_a_repair_run_that_spends_the_budget_stops_before_its_next_model_call(
    database: Engine,
    engine: AsyncEngine,
    run_id: str,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("ZUMI_HARNESS_SOURCE_REFRESH__DAILY_REPAIR_TOKENS", "100")
    get_settings.cache_clear()
    wiki = WikiSettings(dir=tmp_path / "runs")
    old = await _cited(engine, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    read = _call("read_file", "call-1", file_path="/wiki/k8s/pods.md")
    read.usage_metadata = {"input_tokens": 90, "output_tokens": 20, "total_tokens": 110}
    model = ScriptedChatModel(
        replies=[read, *(AIMessage("Nothing to change.") for _ in range(4))]
    )

    state = await _refresh(run_id, model, browser, wiki, old)

    assert len(model.requests) == 1
    assert state["source_refresh"]["outcome"] == "over_budget"
    assert f"k8s/pods.md: They share a network [{old}:2]." in state["messages"][-1].text
    assert _check(database, old) == ("changed", NEW_ID, _tomorrow())
    landed = (_landed(wiki_api.access, tmp_path) / "k8s/pods.md").read_text()
    assert f"==[outdated] They share a network [{old}:2].==" in landed
