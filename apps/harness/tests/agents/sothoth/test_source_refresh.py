import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.spend_limit_middleware import SPEND_REACHED
from src.agents.sothoth.wiki_middleware import NOTES_UNSAVED
from src.app.agui.usage import RunUsage
from src.app.container import sothoth as sothoth_container
from src.clients.zumi_api import RunTokenAuth, WikiAccess
from src.core.config import WikiSettings, get_settings
from src.features.sources.repository import delete_uncited_reads
from src.infrastructure.sources.lines import snapshot_text, source_id, text_sha256
from src.infrastructure.sources.pages import page_lines
from src.infrastructure.wiki import open_checkout, save_checkout
from src.jobs import retry_refreshes
from tests.agents.sothoth.test_spend_limit import _spent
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
from tests.features.conftest import _rows
from tests.infrastructure.sources.test_refresh import (
    NEW,
    OLD,
    Site,
    _check,
    _checker,
    _cite,
    _refreshes,
)
from tests.infrastructure.sources.test_reuse import _run_of

__all__ = ["browser", "wiki_api", "wiki_repo"]

NEW_ID = source_id(
    text_sha256(
        snapshot_text(page_lines(NEW, "https://example.org/pods", 10_000).lines)
    )
)
"""The id NEW's text gets"""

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


def _first_snapshot(database: Engine, source: UUID) -> str:
    """The snapshot of source's first version"""
    with database.connect() as connection:
        return connection.execute(
            text(
                "SELECT snapshot_id FROM research_source_versions"
                " WHERE source_id = :source AND version = 1"
            ),
            {"source": source},
        ).scalar_one()


async def _changed(
    sessions: async_sessionmaker[AsyncSession], database: Engine, source: UUID
) -> None:
    """Runs source's check as the runner does while its address serves NEW"""
    await _check(
        sessions, database, _checker(sessions, httpx.MockTransport(Site(NEW))), source
    )


async def _cited(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    access: WikiAccess,
    wiki: WikiSettings,
) -> tuple[UUID, str]:
    """A source USER cited at OLD, whose check found NEW and sent USER its refresh, with
    a note citing OLD's snapshot; the source and that snapshot"""
    source = await _cite(sessions, _run_of(database, USER), Site(OLD))
    await _changed(sessions, database, source)
    old = _first_snapshot(database, source)
    await _seed_note(
        access,
        wiki,
        f"# Pods\n\nPods run containers [{old}:1]. They share a network [{old}:2].\n",
    )
    return source, old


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


def _retried(database: Engine, source: UUID) -> bool:
    """Whether USER still has an outdated citation of source"""
    with database.connect() as connection:
        return bool(
            connection.execute(
                text(
                    "SELECT count(*) FROM outdated_citations"
                    " WHERE user_id = :user AND source_id = :source"
                ),
                {"user": USER, "source": source},
            ).scalar_one()
        )


def _ended_before(database: Engine, run_id: UUID) -> None:
    """Starts run_id a day ago, as the runner does, after every other run ended 8 days
    ago"""
    with database.begin() as connection:
        connection.execute(
            text(
                "UPDATE runs SET finished_at = now() - interval '8 days'"
                " WHERE id <> :run"
            ),
            {"run": run_id},
        )
        connection.execute(
            text(
                "UPDATE runs SET started_at = now() - interval '1 day' WHERE id = :run"
            ),
            {"run": run_id},
        )


async def _refresh(
    run_id: UUID,
    model: ScriptedChatModel,
    browser,
    wiki: WikiSettings,
    source: UUID,
    usage: RunUsage | None = None,
) -> dict:
    async with _open(
        RunTokenAuth(_zumi_api(), run_id, UUID(USER), registered=True),
        model,
        browser,
        wiki,
        run_id=run_id,
    ) as graph:
        return await graph.ainvoke(
            {"messages": [HumanMessage("Refresh the notes")], "refresh": str(source)},
            {
                "configurable": {"thread_id": "refresh"},
                "callbacks": [] if usage is None else [usage],
            },
        )


async def test_a_changed_source_moves_its_exact_sentences_and_sends_the_rest_to_repair(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source, old = await _cited(sessions, database, wiki_api.access, wiki)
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

    state = await _refresh(run_id, model, browser, wiki, source)

    assert state["source_refresh"]["outcome"] == "repairing"
    assert state["source_refresh"]["leftovers"] == [
        {"page": "k8s/pods.md", "claim": f"They share a network [{old}:2]."}
    ]
    assert f"They share a network [{old}:2]." in model.requests[0][0].text
    landed = (_landed(wiki_api.access, tmp_path) / "k8s/pods.md").read_text()
    assert landed == (
        f"# Pods\n\nPods run containers [{new}:1]. Each has one IP address [{new}:2].\n"
    )
    assert not _retried(database, source)
    assert "".join(state["saved_notes"]["k8s/pods.md"]) == landed


async def test_over_the_daily_budget_the_rest_waits_for_tomorrow_without_a_model(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("ZUMI_HARNESS_SOURCE_REFRESH__DAILY_REPAIR_TOKENS", "0")
    get_settings.cache_clear()
    wiki = WikiSettings(dir=tmp_path / "runs")
    source, old = await _cited(sessions, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    model = ScriptedChatModel(replies=[])

    state = await _refresh(run_id, model, browser, wiki, source)

    new = NEW_ID
    assert model.requests == []
    assert state["source_refresh"]["outcome"] == "over_budget"
    assert f"They share a network [{old}:2]." in state["messages"][-1].text
    landed = (_landed(wiki_api.access, tmp_path) / "k8s/pods.md").read_text()
    assert landed == (
        f"# Pods\n\nPods run containers [{new}:1]. "
        f"==[outdated] They share a network [{old}:2].==\n"
    )
    assert _retried(database, source)


@pytest.mark.parametrize("attempts", [0, 1, 3], ids=["first", "retry", "last retry"])
async def test_a_refresh_over_the_users_daily_limit_is_sent_again_the_next_day_uncounted(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    attempts: int,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source, _ = await _cited(sessions, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    with database.begin() as connection:
        connection.execute(text("DELETE FROM outbox"))
        connection.execute(
            text("UPDATE outdated_citations SET attempts = :attempts"),
            {"attempts": attempts},
        )
    await _spent(sessions, "5")
    model = ScriptedChatModel(replies=[])

    state = await _refresh(run_id, model, browser, wiki, source)
    waiting = _rows(
        database,
        "SELECT subject, message, next_attempt_at"
        " = date_trunc('day', now(), 'UTC') + interval '1 day' AS midnight FROM outbox",
    )
    with database.begin() as connection:
        for table, column in (
            ("run_model_usage", "created_at"),
            ("run_tool_usage", "created_at"),
            ("outbox", "next_attempt_at"),
            ("outdated_citations", "next_attempt_at"),
        ):
            connection.execute(
                text(f"UPDATE {table} SET {column} = {column} - interval '1 day'")
            )
    retried = await retry_refreshes(sessions, 3)
    left = _rows(
        database,
        "SELECT attempts, (SELECT count(*) FROM outbox) AS sent"
        " FROM outdated_citations",
    )
    _serve(monkeypatch, OLD)
    again = await _refresh(run_id, model, browser, wiki, source)

    assert model.requests == []
    assert state["messages"][-1].text.startswith(SPEND_REACHED)
    assert state["source_refresh"] is None
    assert waiting == [
        {
            "subject": "citations.refresh",
            "message": {"userId": USER, "sourceId": str(source)},
            "midnight": True,
        }
    ]
    assert retried
    assert left == [{"attempts": attempts, "sent": 1}]
    assert again["source_refresh"] is not None


async def test_a_source_that_cant_be_read_again_is_retried(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source, _ = await _cited(sessions, database, wiki_api.access, wiki)
    monkeypatch.setattr(
        sothoth_container,
        "PublicTransport",
        lambda: httpx.MockTransport(lambda request: httpx.Response(404)),
    )

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, source)

    assert state["source_refresh"]["outcome"] == "unreadable"
    assert _retried(database, source)


async def test_a_source_with_no_older_text_ends_the_refresh_without_a_model(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source = await _cite(sessions, _run_of(database, USER), Site(OLD))
    old = _first_snapshot(database, source)
    note = f"# Pods\n\nPods run containers [{old}:1].\n"
    await _seed_note(wiki_api.access, wiki, note)
    _serve(monkeypatch, OLD)
    model = ScriptedChatModel(replies=[])

    state = await _refresh(run_id, model, browser, wiki, source)

    assert model.requests == []
    assert state["source_refresh"]["outcome"] == "unchanged"
    assert (_landed(wiki_api.access, tmp_path) / "k8s/pods.md").read_text() == note


async def test_a_page_the_user_wrote_in_keeps_its_lines_and_only_changed_claims_are_left(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("ZUMI_HARNESS_SOURCE_REFRESH__DAILY_REPAIR_TOKENS", "0")
    get_settings.cache_clear()
    wiki = WikiSettings(dir=tmp_path / "runs")
    source = await _cite(sessions, _run_of(database, USER), Site(OLD))
    old = _first_snapshot(database, source)
    note = f"# Pods\n\nPods run containers [{old}:1]. They share a network [{old}:2].\n"
    _push_as_user(wiki_api.access.repo_url, tmp_path / "user", note)
    _serve(monkeypatch, NEW)

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, source)

    assert state["source_refresh"]["leftovers"] == [
        {"page": "pods.md", "claim": f"They share a network [{old}:2]."}
    ]
    assert (_landed(wiki_api.access, tmp_path) / "pods.md").read_text() == note
    assert f"pages with lines you wrote still cite {old}" in state["messages"][-1].text


async def test_a_moved_answer_mentions_the_users_lines_only_when_a_page_has_them(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source = await _cite(sessions, _run_of(database, USER), Site(OLD))
    old = _first_snapshot(database, source)
    await _seed_note(
        wiki_api.access, wiki, f"# Pods\n\nPods run containers [{old}:1].\n"
    )
    _serve(monkeypatch, NEW)

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, source)

    assert state["source_refresh"]["outcome"] == "moved"
    assert "lines you wrote" not in state["messages"][-1].text


async def test_a_repair_that_leaves_a_claim_is_sent_back_then_marked_and_retried(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source, old = await _cited(sessions, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    sent_back = get_settings().source_refresh.max_repairs
    model = ScriptedChatModel(
        replies=[AIMessage("Nothing to change.") for _ in range(sent_back + 2)]
    )

    state = await _refresh(run_id, model, browser, wiki, source)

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
    assert _retried(database, source)
    assert "".join(state["saved_notes"]["k8s/pods.md"]) == landed


async def test_a_repair_sent_back_that_then_fixes_the_claim_is_done(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source, old = await _cited(sessions, database, wiki_api.access, wiki)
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

    await _refresh(run_id, model, browser, wiki, source)

    assert len(model.requests) == 3
    assert not _retried(database, source)


async def test_a_refresh_whose_save_fails_is_retried(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source, old = await _cited(sessions, database, wiki_api.access, wiki)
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

    state = await _refresh(run_id, model, browser, wiki, source)

    assert f"\n\n{NOTES_UNSAVED} " in state["messages"][-1].text
    assert _retried(database, source)
    with database.connect() as connection:
        assert connection.execute(
            text("SELECT cited FROM research_reads WHERE version = 1")
        ).all() == [(True,)]


async def test_a_page_the_user_wrote_in_is_listed_and_not_refreshed_again(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source = await _cite(sessions, _run_of(database, USER), Site(OLD))
    await _changed(sessions, database, source)
    old = _first_snapshot(database, source)
    note = f"# Pods\n\nPods run containers [{old}:1].\n"
    _push_as_user(wiki_api.access.repo_url, tmp_path / "user", note)
    _serve(monkeypatch, NEW)

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, source)

    assert state["source_refresh"]["outcome"] == "moved"
    assert (_landed(wiki_api.access, tmp_path) / "pods.md").read_text() == note
    assert f"- pods.md: Pods run containers [{old}:1]." in state["messages"][-1].text
    assert not _retried(database, source)


@pytest.mark.parametrize(
    ("limit", "value"),
    [("SOURCE_REFRESH__DAILY_REPAIR_TOKENS", "100"), ("SPEND__RUN_LIMIT", "0.00001")],
)
async def test_a_repair_run_that_reaches_a_limit_stops_before_its_next_model_call(
    limit: str,
    value: str,
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv(f"ZUMI_HARNESS_{limit}", value)
    get_settings.cache_clear()
    wiki = WikiSettings(dir=tmp_path / "runs")
    source, old = await _cited(sessions, database, wiki_api.access, wiki)
    _serve(monkeypatch, NEW)
    read = _call("read_file", "call-1", file_path="/wiki/k8s/pods.md")
    read.usage_metadata = {"input_tokens": 90, "output_tokens": 20, "total_tokens": 110}
    model = ScriptedChatModel(
        replies=[read, *(AIMessage("Nothing to change.") for _ in range(4))]
    )
    with database.begin() as connection:
        connection.execute(
            text(
                "UPDATE threads SET kind = 'background', subject = 'source_refresh'"
                " WHERE id = (SELECT thread_id FROM runs WHERE id = :run)"
            ),
            {"run": run_id},
        )
    usage = RunUsage(
        "research-agent",
        "openai",
        get_settings().spend,
        sessions,
        UUID(USER),
        run_id,
    )

    state = await _refresh(run_id, model, browser, wiki, source, usage)

    assert len(model.requests) == 1
    assert state["source_refresh"]["outcome"] == "over_budget"
    assert f"k8s/pods.md: They share a network [{old}:2]." in state["messages"][-1].text
    assert _retried(database, source)
    landed = (_landed(wiki_api.access, tmp_path) / "k8s/pods.md").read_text()
    assert f"==[outdated] They share a network [{old}:2].==" in landed


async def test_a_refresh_uncites_the_users_reads_of_text_no_page_cites_so_the_sweep_deletes_them(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source = await _cite(sessions, _run_of(database, USER), Site(OLD))
    await _changed(sessions, database, source)
    old = _first_snapshot(database, source)
    await _seed_note(
        wiki_api.access, wiki, f"# Pods\n\nPods run containers [{old}:1].\n"
    )
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_reads (run_id, source_id, version, found_by,"
                " cited) VALUES (:run, :source, 2, 'agent', true)"
            ),
            {"run": _run_of(database, USER), "source": source},
        )
    _ended_before(database, run_id)
    _serve(monkeypatch, NEW)

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, source)
    with database.begin() as connection:
        cited = connection.execute(
            text(
                "SELECT version, cited FROM research_reads WHERE run_id <> :run"
                " ORDER BY version"
            ),
            {"run": run_id},
        ).all()
    async with sessions.begin() as session:
        await delete_uncited_reads(session, timedelta(days=7))

    assert state["source_refresh"]["outcome"] == "moved"
    assert cited == [(1, False), (2, True)]
    with database.connect() as connection:
        assert connection.execute(
            text(
                "SELECT version, cited FROM research_reads WHERE run_id <> :run"
                " ORDER BY version"
            ),
            {"run": run_id},
        ).all() == [(2, True)]


async def test_a_refresh_leaves_cited_the_reads_of_a_run_that_ended_after_it_started(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    earlier = _run_of(database, USER)
    source = await _cite(sessions, earlier, Site(OLD))
    await _changed(sessions, database, source)
    await _seed_note(wiki_api.access, wiki, "# Pods\n\nPods run containers.\n")
    _ended_before(database, run_id)
    later = _run_of(database, USER)
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_reads (run_id, source_id, version, found_by,"
                " cited) VALUES (:run, :source, 1, 'agent', true)"
            ),
            {"run": later, "source": source},
        )
        connection.execute(
            text("UPDATE runs SET finished_at = now() WHERE id = :run"),
            {"run": later},
        )
    _serve(monkeypatch, NEW)

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, source)

    assert state["source_refresh"]["outcome"] == "moved"
    with database.connect() as connection:
        assert connection.execute(
            text(
                "SELECT run_id = :later, cited FROM research_reads"
                " WHERE version = 1 ORDER BY 1"
            ),
            {"later": later},
        ).all() == [(False, False), (True, True)]


async def test_a_user_whose_refresh_found_no_page_citing_the_source_gets_no_refresh_on_its_next_change(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    source = await _cite(sessions, _run_of(database, USER), Site(OLD))
    await _changed(sessions, database, source)
    await _seed_note(wiki_api.access, wiki, "# Pods\n\nPods run containers.\n")
    _ended_before(database, run_id)
    _serve(monkeypatch, NEW)

    state = await _refresh(run_id, ScriptedChatModel(replies=[]), browser, wiki, source)
    await _check(
        sessions,
        database,
        _checker(
            sessions,
            httpx.MockTransport(Site(NEW.replace(b"one IP address", b"two ports"))),
        ),
        source,
    )

    assert state["source_refresh"]["outcome"] == "moved"
    assert len(_refreshes(database)) == 1
