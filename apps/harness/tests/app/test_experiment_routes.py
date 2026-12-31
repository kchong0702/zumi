import asyncio
import json
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from agent_runtime import AgentRuntime, RunContext, RunHandler, RunStatus
from e2b import AsyncSandbox, RateLimitException
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from langgraph.store.memory import InMemoryStore
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from src.app.app import create_app
from src.app.container import Container
from src.clients.sandbox import open_sandbox
from src.clients.zumi_api import WikiAccess
from src.core.config import ExperimentSettings, SandboxSettings, get_settings
from src.features.experiments.enums import Comparison, Verdict
from src.features.experiments.repository import create_experiment, list_experiment_runs
from src.features.experiments.schemas import ExperimentRunRead
from src.infrastructure.experiments import code_sha256, execute_experiment, write_code
from src.infrastructure.wiki import open_checkout, save_checkout
from src.shared.author.enums import Author
from tests.agents.zumi.test_capabilities import _spent
from tests.agents.zumi.test_zumi import _until
from tests.clients.test_zumi_api import _claims, _harness, _serve
from tests.conftest import DATABASE_URL, USER, Realm, unbilled
from tests.fixtures.local_e2b import LocalE2B

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SCORE = (
    "import json\n"
    "hits = sum(1 for n in range(200) if n % 10)\n"
    "print('scored', hits)\n"
    "json.dump({'accuracy': hits / 200}, open('metrics.json', 'w'))\n"
)
EDITED = SCORE.replace("n % 10", "n % 4")
PODS = "# Pods\n\nA pod runs containers.\n"


@dataclass
class ZumiApiStandIn:
    realm: Realm
    access: WikiAccess
    registered: list[str] = field(default_factory=list)
    ended: list[str] = field(default_factory=list)


def _zumi_api(api: ZumiApiStandIn) -> FastAPI:
    """A Zumi API that registers runs as their user, hands the harness their user's
    wiki token and ends them"""
    app = FastAPI()

    @app.put("/api/runs/{run_id}")
    async def register(run_id: UUID, request: Request) -> Response:
        claims = _claims(api.realm, request)
        if claims is None or claims["sub"] != USER:
            return Response(status_code=401)
        api.registered.append(str(run_id))
        return Response(status_code=204)

    @app.post("/api/wiki-tokens")
    async def wiki_token(request: Request) -> Response:
        asked = await request.json()
        if not _harness(api.realm, request) or asked["runId"] not in api.registered:
            return Response(status_code=403)
        return JSONResponse(api.access.model_dump(by_alias=True))

    @app.delete("/api/runs/{run_id}")
    async def end(run_id: UUID, request: Request) -> Response:
        api.ended.append(str(run_id))
        return Response(status_code=204)

    return app


@pytest.fixture
def api(
    realm: Realm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ZumiApiStandIn]:
    """A Zumi API stand-in for USER's wiki, a bare repo, which the app's settings
    point at with an E2B key"""
    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "--quiet", "--bare", "--initial-branch=main", str(remote)],
        check=True,
    )
    found = ZumiApiStandIn(
        realm, WikiAccess(repoUrl=str(remote), accessToken="unused", expiresIn=900)
    )
    for url in _serve(_zumi_api(found), path=""):
        monkeypatch.setenv("ZUMI_HARNESS_MCP__URL", f"{url}/api/mcp")
        monkeypatch.setenv("ZUMI_HARNESS_MCP__API_URL", url)
        monkeypatch.setenv("E2B_API_KEY", "e2b-test")
        monkeypatch.setenv("ZUMI_HARNESS_WIKI__DIR", str(tmp_path / "checkouts"))
        get_settings.cache_clear()
        yield found


def _app() -> FastAPI:
    """The harness, with a store for the user's preferences"""
    app = create_app(Container())
    app.state.store = InMemoryStore()
    return app


def _git(clone: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(clone), *args], check=True, capture_output=True, text=True
    ).stdout


def _clone(api: ZumiApiStandIn, tmp_path: Path, name: str) -> Path:
    clone = tmp_path / name
    subprocess.run(
        ["git", "clone", "--quiet", api.access.repo_url, str(clone)], check=True
    )
    return clone


def _commit_as_ada(clone: Path, note: str, text: str) -> None:
    (clone / note).write_text(text)
    _git(clone, "add", "--all")
    _git(
        clone,
        "-c",
        "user.email=ada@example.org",
        "-c",
        "user.name=Ada",
        "commit",
        "-qm",
        "mine",
    )
    _git(clone, "push", "--quiet", "origin", "HEAD:main")


async def _ran_by_the_agent(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, api: ZumiApiStandIn
):
    """The research agent's experiment, its code and a note in the wiki, run once"""
    settings = get_settings()

    async def granted() -> WikiAccess:
        return api.access

    files = {"score.py": SCORE}
    async with open_checkout(settings.wiki, granted) as checkout:
        (checkout.path / "k8s").mkdir()
        (checkout.path / "k8s/pods.md").write_text(PODS)
        write_code(checkout.path, "modulo-hits", files)
        await save_checkout(checkout, settings.wiki, granted, (), "seed")
    experiment = await create_experiment(
        sessions,
        user_id=UUID(USER),
        name="modulo-hits",
        hypothesis="Nine in ten numbers aren't multiples of ten.",
        metric_name="accuracy",
        operator=Comparison.at_least,
        threshold=0.8,
        script_path="score.py",
        files=files,
        code_sha256=code_sha256("score.py", files),
        author=Author.agent,
        run_id=run_id,
    )
    async with open_sandbox(
        SandboxSettings(), "zumi-code", SecretStr("key"), run_id, unbilled
    ) as sandbox:
        return await execute_experiment(
            sessions,
            sandbox.start,
            ExperimentSettings(),
            experiment,
            Author.agent,
        )


async def _ran_again(
    sessions: async_sessionmaker[AsyncSession], run: ExperimentRunRead
) -> ExperimentRunRead:
    """The research agent's experiment, run once more"""
    async with open_sandbox(
        SandboxSettings(), "zumi-code", SecretStr("key"), uuid4(), unbilled
    ) as sandbox:
        return await execute_experiment(
            sessions,
            sandbox.start,
            ExperimentSettings(),
            run.experiment,
            Author.agent,
        )


def _sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        events.append((lines["event"], json.loads(lines["data"])))
    return events


async def test_the_user_adds_an_experiment_to_a_note_edits_its_code_and_reruns_it(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    database: Engine,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    headers = realm.headers()

    viewed = client.get("/experiments/modulo-hits", headers=headers)
    added = client.post(
        "/experiments/modulo-hits/note",
        headers=headers,
        json={"note": "k8s/pods.md", "run": f"run_{first.id}"},
    )
    filed = _clone(api, tmp_path, "filed")
    (filed / "experiments/modulo-hits/score.py").write_text(EDITED)
    _git(
        filed,
        "-c",
        "user.email=ada@example.org",
        "-c",
        "user.name=Ada",
        "commit",
        "-qam",
        "my edit",
    )
    _git(filed, "push", "--quiet", "origin", "HEAD:main")
    edited = client.get("/experiments/modulo-hits", headers=headers)
    rerun = client.post("/experiments/modulo-hits/runs?dailyLimit=5", headers=headers)
    after = client.get("/experiments/modulo-hits", headers=headers)
    landed = _clone(api, tmp_path, "landed")

    assert viewed.status_code == 200
    assert viewed.json()["edited"] is False
    assert viewed.json()["runs"][0]["result"] == {"accuracy": "0.9"}
    assert added.status_code == 200
    assert viewed.json()["output"] == "scored 180\n"
    assert viewed.json()["scriptPath"] == "score.py"
    assert viewed.json()["editedFiles"] == []
    assert edited.json()["edited"] is True
    assert edited.json()["editedFiles"] == ["score.py"]
    events = _sse(rerun.text)
    assert [event for event, _ in events] == ["started", "output", "finished"]
    assert events[1][1] == {"output": "scored 150\n"}
    card = events[2][1]
    assert (card["startedBy"], card["verdict"], card["result"]) == (
        "user",
        "refuted",
        {"accuracy": "0.75"},
    )
    assert card["codeSha256"] == code_sha256("score.py", {"score.py": EDITED})
    assert after.json()["edited"] is False
    assert after.json()["editedFiles"] == ["score.py"]
    assert after.json()["output"] == "scored 150\n"
    assert [run["changedFiles"] for run in after.json()["runs"]] == [["score.py"], []]
    assert [run["run"] for run in after.json()["runs"]] == [
        card["run"],
        f"run_{first.id}",
    ]
    note = (landed / "k8s/pods.md").read_text()
    assert note.startswith(PODS)
    assert f"| accuracy | 0.75 [{card['run']}:accuracy] |" in note
    assert f"run_{first.id}" not in note
    assert note.count("<!-- experiment modulo-hits -->") == 1
    assert _git(landed, "log", "-1", "--format=%ae", "--", "k8s/pods.md").strip() == (
        get_settings().wiki.author_email
    )
    assert (landed / "experiments/modulo-hits/score.py").read_text() == EDITED
    assert api.ended == api.registered
    with database.connect() as connection:
        [call] = connection.execute(
            text("SELECT user_id, run_id, tool, provider, cost FROM run_tool_usage")
        )
    assert str(call.run_id) in api.registered
    assert (call.user_id, call.tool, call.provider) == (UUID(USER), "sandbox", "e2b")
    assert call.cost > 0


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"note": "experiments/modulo-hits/notes.md", "run": "run_1"}, 422),
        ({"note": "Sources/src_0.md", "run": "run_1"}, 422),
        ({"note": "media/img_0.md", "run": "run_1"}, 422),
        ({"note": "k8s/missing.md", "run": "run_1"}, 404),
        ({"note": "k8s/pods.md", "run": "run_99"}, 404),
        ({"note": "../outside.md", "run": "run_1"}, 422),
    ],
)
async def test_an_experiment_is_added_only_to_a_note_of_the_users_wiki(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    body: dict[str, str],
    status: int,
):
    await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())

    response = client.post(
        "/experiments/modulo-hits/note", headers=realm.headers(), json=body
    )

    assert response.status_code == status


async def test_another_users_experiment_is_not_found(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
):
    await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    other = realm.headers(sub="0b7e1c2d-3f4a-4b5c-8d6e-7f8091a2b3c4")

    assert client.get("/experiments/modulo-hits", headers=other).status_code == 404
    assert (
        client.post(
            "/experiments/modulo-hits/runs?dailyLimit=5", headers=other
        ).status_code
        == 404
    )


async def test_a_rerun_at_the_daily_limit_is_refused_before_a_sandbox_starts(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    database: Engine,
):
    await _ran_by_the_agent(sessions, run_id, api)
    _spent(database, "2")
    client = TestClient(_app())

    refused = client.post(
        "/experiments/modulo-hits/runs?dailyLimit=2", headers=realm.headers()
    )

    assert refused.status_code == 402
    assert refused.json()["detail"] == (
        "You've reached your daily limit of $2.00. You can raise it in Usage, or carry "
        "on after it resets."
    )
    assert len(local_e2b.sandboxes) == 1
    assert api.registered == []


async def test_a_rerun_streams_what_the_code_prints_while_it_runs(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    clone = _clone(api, tmp_path, "slow")
    (clone / "experiments/modulo-hits/score.py").write_text(
        "import time\nprint('first', flush=True)\ntime.sleep(1)\n" + SCORE
    )
    _git(
        clone,
        "-c",
        "user.email=ada@example.org",
        "-c",
        "user.name=Ada",
        "commit",
        "-qam",
        "slow",
    )
    _git(clone, "push", "--quiet", "origin", "HEAD:main")

    events = _sse(
        client.post(
            "/experiments/modulo-hits/runs?dailyLimit=5", headers=realm.headers()
        ).text
    )

    outputs = [data["output"] for event, data in events if event == "output"]
    assert outputs[0] == "first\n"
    assert "".join(outputs) == "first\nscored 180\n"
    assert events[-1][0] == "finished"


async def test_a_rerun_whose_sandbox_fails_streams_why_and_is_logged_failed(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    monkeypatch: pytest.MonkeyPatch,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())

    async def refused(**kwargs: object) -> object:
        raise RateLimitException("Rate limit exceeded <!-- /experiment x -->")

    monkeypatch.setattr(AsyncSandbox, "create", refused)
    events = _sse(
        client.post(
            "/experiments/modulo-hits/runs?dailyLimit=5", headers=realm.headers()
        ).text
    )
    runs = client.get("/experiments/modulo-hits", headers=realm.headers())

    assert events == [
        ("started", {"name": "modulo-hits"}),
        (
            "failed",
            {"code": "not_run", "message": "The sandbox failed: RateLimitException"},
        ),
    ]
    latest, earlier = runs.json()["runs"]
    assert (latest["startedBy"], latest["verdict"], latest["error"]) == (
        "user",
        "failed",
        "The sandbox failed: RateLimitException",
    )
    assert earlier["run"] == f"run_{first.id}"


async def test_adding_to_a_note_another_edit_changed_meanwhile_keeps_both_in_code(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    other = _clone(api, tmp_path, "other")

    async def after_another_edit(*args: Any, **asked: Any) -> None:
        if (other / "k8s/pods.md").read_text() == PODS + "Ada's line.\n":
            await save_checkout(*args, **asked)
            return
        (other / "k8s/pods.md").write_text(PODS + "Ada's line.\n")
        _git(
            other,
            "-c",
            "user.email=ada@example.org",
            "-c",
            "user.name=Ada",
            "commit",
            "-qam",
            "mine",
        )
        _git(other, "push", "--quiet", "origin", "HEAD:main")
        await save_checkout(*args, **asked)

    monkeypatch.setattr(
        import_module("src.features.experiments.service"),
        "save_checkout",
        after_another_edit,
    )
    added = client.post(
        "/experiments/modulo-hits/note",
        headers=realm.headers(),
        json={"note": "k8s/pods.md", "run": f"run_{first.id}"},
    )
    note = (_clone(api, tmp_path, "landed") / "k8s/pods.md").read_text()

    assert added.status_code == 200
    assert note.startswith(PODS + "Ada's line.\n\n<!-- experiment modulo-hits -->\n")
    assert f"| accuracy | 0.9 [run_{first.id}:accuracy] |" in note
    assert note.count("<!-- experiment modulo-hits -->") == 1


async def test_a_rerun_whose_code_cannot_run_streams_why_it_failed(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    clone = _clone(api, tmp_path, "removed")
    _git(clone, "rm", "-q", "experiments/modulo-hits/score.py")
    _git(
        clone,
        "-c",
        "user.email=ada@example.org",
        "-c",
        "user.name=Ada",
        "commit",
        "-qm",
        "gone",
    )
    _git(clone, "push", "--quiet", "origin", "HEAD:main")

    events = _sse(
        client.post(
            "/experiments/modulo-hits/runs?dailyLimit=5", headers=realm.headers()
        ).text
    )

    assert events == [
        ("started", {"name": "modulo-hits"}),
        (
            "failed",
            {
                "code": "not_run",
                "message": "The script 'score.py' isn't a .py file in files",
            },
        ),
    ]


@pytest.mark.parametrize(
    ("max_running", "max_running_per_user", "refused"),
    [
        (
            8,
            2,
            (
                "As many of your experiments as may run at once are running: run this "
                "one once one of them ends"
            ),
        ),
        (
            2,
            3,
            (
                "As many experiments as the harness runs at once are running: try again "
                "later"
            ),
        ),
    ],
)
async def test_runs_past_a_cap_get_429_before_the_wiki_is_reached(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    max_running: int,
    max_running_per_user: int,
    refused: str,
):
    await _ran_by_the_agent(sessions, run_id, api)
    clone = _clone(api, tmp_path, "slow")
    (clone / "experiments/modulo-hits/score.py").write_text(
        "import time\ntime.sleep(2)\n" + SCORE
    )
    _git(
        clone,
        "-c",
        "user.email=ada@example.org",
        "-c",
        "user.name=Ada",
        "commit",
        "-qam",
        "slow",
    )
    _git(clone, "push", "--quiet", "origin", "HEAD:main")
    monkeypatch.setenv("ZUMI_HARNESS_EXPERIMENTS__MAX_RUNNING", str(max_running))
    monkeypatch.setenv(
        "ZUMI_HARNESS_EXPERIMENTS__MAX_RUNNING_PER_USER", str(max_running_per_user)
    )
    get_settings.cache_clear()
    registered = len(api.registered)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()),
        base_url="http://harness",
    ) as client:

        async def run(after_s: float) -> httpx.Response:
            await asyncio.sleep(after_s)
            return await client.post(
                "/experiments/modulo-hits/runs?dailyLimit=5", headers=realm.headers()
            )

        responses = await asyncio.gather(run(0), run(0), run(0), run(1))

    statuses = [response.status_code for response in responses]
    assert (sorted(statuses[:3]), statuses[3]) == ([200, 200, 429], 429)
    assert {
        (response.json()["detail"], response.headers["Retry-After"])
        for response in responses
        if response.status_code == 429
    } == {(refused, "5")}
    assert len(api.registered) == registered + 2
    assert len(local_e2b.sandboxes) == 1 + 2


async def test_a_rerun_whose_client_leaves_is_logged_cancelled_with_its_output(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    await _ran_by_the_agent(sessions, run_id, api)
    clone = _clone(api, tmp_path, "left")
    (clone / "experiments/modulo-hits/score.py").write_text(
        "import time\nprint('first', flush=True)\ntime.sleep(60)\n" + SCORE
    )
    _git(
        clone,
        "-c",
        "user.email=ada@example.org",
        "-c",
        "user.name=Ada",
        "commit",
        "-qam",
        "slow",
    )
    _git(clone, "push", "--quiet", "origin", "HEAD:main")
    printed = asyncio.Event()
    asked = False

    async def receive() -> dict[str, Any]:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await printed.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if b"event: output" in message.get("body", b""):
            printed.set()

    async with asyncio.timeout(30):
        await _app()(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/experiments/modulo-hits/runs",
                "raw_path": b"/experiments/modulo-hits/runs",
                "root_path": "",
                "query_string": b"dailyLimit=5",
                "headers": [
                    (b"authorization", realm.headers()["Authorization"].encode())
                ],
                "server": ("harness", 80),
                "client": ("127.0.0.1", 50000),
            },
            receive,
            send,
        )

    latest = (await list_experiment_runs(sessions, UUID(USER), "modulo-hits"))[0]
    assert (latest.started_by, latest.verdict, latest.error, latest.output) == (
        Author.user,
        Verdict.failed,
        "The run was cancelled",
        "first\n",
    )
    assert local_e2b.sandboxes[-1].killed
    assert not any((tmp_path / "checkouts").iterdir())
    assert api.ended == api.registered


def _undo(client: TestClient, realm: Realm, run: str, note: str) -> httpx.Response:
    return client.delete(
        "/experiments/modulo-hits/note",
        headers=realm.headers(),
        params={"run": run, "note": note},
    )


def _add(client: TestClient, realm: Realm, run: str, note: str) -> httpx.Response:
    return client.post(
        "/experiments/modulo-hits/note",
        headers=realm.headers(),
        json={"note": note, "run": run},
    )


@pytest.mark.parametrize("ending", ["\n", "\n\n\n", "\r\n"])
async def test_undo_leaves_the_users_own_note_exactly_as_it_was_and_twice_does_nothing(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
    ending: str,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    clone = _clone(api, tmp_path, "mine")
    written = f"# Hits\n\nMy own line.{ending}"
    _commit_as_ada(clone, "k8s/hits.md", written)
    client = TestClient(_app())
    run = f"run_{first.id}"

    added = _add(client, realm, run, "k8s/hits.md")
    again = _add(client, realm, run, "k8s/hits.md")
    filed = _clone(api, tmp_path, "filed")
    undone = _undo(client, realm, run, "k8s/hits.md")
    twice = _undo(client, realm, run, "k8s/hits.md")
    landed = _clone(api, tmp_path, "landed")

    assert (added.status_code, again.status_code) == (200, 200)
    assert f"0.9 [{run}:accuracy]" in (filed / "k8s/hits.md").read_text()
    assert (undone.status_code, twice.status_code) == (200, 200)
    assert (landed / "k8s/hits.md").read_bytes() == written.encode()


async def test_undo_puts_the_earlier_result_back_and_keeps_later_edits(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    second = await _ran_again(sessions, first)
    one, two = f"run_{first.id}", f"run_{second.id}"
    client = TestClient(_app())
    clone = _clone(api, tmp_path, "mine")

    _add(client, realm, one, "k8s/pods.md")
    _git(clone, "pull", "--quiet", "origin", "main")
    before = (clone / "k8s/pods.md").read_text() + "\nBelow the result.\n"
    _commit_as_ada(clone, "k8s/pods.md", before)
    _add(client, realm, two, "k8s/pods.md")
    _git(clone, "pull", "--quiet", "origin", "main")
    newer = (clone / "k8s/pods.md").read_text()
    _commit_as_ada(clone, "k8s/pods.md", f"{newer}\nAdded after it.\n")
    back = _undo(client, realm, two, "k8s/pods.md")
    landed = _clone(api, tmp_path, "landed")
    out = _undo(client, realm, one, "k8s/pods.md")
    last = _clone(api, tmp_path, "last")

    assert one not in newer
    assert (back.status_code, out.status_code) == (200, 200)
    assert (landed / "k8s/pods.md").read_text() == f"{before}\nAdded after it.\n"
    assert (last / "k8s/pods.md").read_text() == (
        f"{PODS}\nBelow the result.\n\nAdded after it.\n"
    )


async def test_undo_keeps_a_result_the_user_wrote_in(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    run = f"run_{first.id}"
    _add(client, realm, run, "k8s/pods.md")
    clone = _clone(api, tmp_path, "mine")
    note = (clone / "k8s/pods.md").read_text()
    mine = note.replace("> **Prediction:**", "> My remark.\n> **Prediction:**")
    _commit_as_ada(clone, "k8s/pods.md", mine)

    undone = _undo(client, realm, run, "k8s/pods.md")
    landed = _clone(api, tmp_path, "landed")

    assert mine != note
    assert undone.status_code == 409
    assert (landed / "k8s/pods.md").read_text() == mine


async def test_a_rerun_says_it_left_a_result_the_user_wrote_in(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    _add(client, realm, f"run_{first.id}", "k8s/pods.md")
    clone = _clone(api, tmp_path, "mine")
    mine = (
        (clone / "k8s/pods.md")
        .read_text()
        .replace("> **Prediction:**", "> My remark.\n> **Prediction:**")
    )
    _commit_as_ada(clone, "k8s/pods.md", mine)

    rerun = client.post(
        "/experiments/modulo-hits/runs?dailyLimit=5", headers=realm.headers()
    )
    viewed = client.get("/experiments/modulo-hits", headers=realm.headers())
    landed = _clone(api, tmp_path, "landed")

    event, data = _sse(rerun.text)[-1]
    assert (event, data["code"]) == ("failed", "result_edited")
    assert [run["startedBy"] for run in viewed.json()["runs"]] == [
        "user",
        "agent",
    ]
    assert (landed / "k8s/pods.md").read_text() == mine


async def test_a_rerun_and_undo_find_the_result_in_a_note_the_user_renamed(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    one = f"run_{first.id}"
    _add(client, realm, one, "k8s/pods.md")
    before = (_clone(api, tmp_path, "before") / "k8s/pods.md").read_text()
    clone = _clone(api, tmp_path, "mine")
    _git(clone, "mv", "k8s/pods.md", "k8s/été.md")
    _commit_as_ada(clone, "k8s/other.md", "# Other\n")

    rerun = client.post(
        "/experiments/modulo-hits/runs?dailyLimit=5", headers=realm.headers()
    )
    two = _sse(rerun.text)[-1][1]["run"]
    updated = (_clone(api, tmp_path, "updated") / "k8s/été.md").read_text()
    _undo(client, realm, two, "k8s/été.md")
    back = (_clone(api, tmp_path, "back") / "k8s/été.md").read_text()
    _git(clone, "pull", "--quiet", "origin", "main")
    _git(clone, "mv", "k8s/été.md", "k8s/again.md")
    _commit_as_ada(clone, "k8s/other.md", "# Another\n")
    _undo(client, realm, one, "k8s/again.md")
    landed = _clone(api, tmp_path, "landed")

    assert f"0.9 [{two}:accuracy]" in updated
    assert back == before
    assert (landed / "k8s/again.md").read_text() == PODS


async def test_undo_of_a_newer_result_the_user_moved_puts_the_earlier_one_back(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    second = await _ran_again(sessions, first)
    client = TestClient(_app())
    _add(client, realm, f"run_{first.id}", "k8s/pods.md")
    before = (_clone(api, tmp_path, "before") / "k8s/pods.md").read_text()
    _add(client, realm, f"run_{second.id}", "k8s/pods.md")
    clone = _clone(api, tmp_path, "mine")
    _git(clone, "mv", "k8s/pods.md", "renamed.md")
    _commit_as_ada(clone, "k8s/other.md", "# Other\n")

    _undo(client, realm, f"run_{second.id}", "k8s/pods.md")
    missed = (_clone(api, tmp_path, "missed") / "renamed.md").read_text()
    _undo(client, realm, f"run_{second.id}", "renamed.md")
    landed = _clone(api, tmp_path, "landed")

    assert f"[run_{second.id}:accuracy]" in missed
    assert (landed / "renamed.md").read_text() == before


async def test_a_result_in_two_notes_is_rerun_in_both_and_undone_in_one(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    clone = _clone(api, tmp_path, "mine")
    _commit_as_ada(clone, "k8s/hits.md", "# Hits\n")
    _add(client, realm, f"run_{first.id}", "k8s/pods.md")
    _add(client, realm, f"run_{first.id}", "k8s/hits.md")
    before = _clone(api, tmp_path, "before")

    rerun = client.post(
        "/experiments/modulo-hits/runs?dailyLimit=5", headers=realm.headers()
    )
    run = _sse(rerun.text)[-1][1]["run"]
    updated = _clone(api, tmp_path, "updated")
    _undo(client, realm, run, "k8s/hits.md")
    landed = _clone(api, tmp_path, "landed")

    for note in ("k8s/pods.md", "k8s/hits.md"):
        assert f"[run_{first.id}:accuracy]" in (before / note).read_text()
        assert f"[{run}:accuracy]" in (updated / note).read_text()
    assert (landed / "k8s/pods.md").read_text() == (updated / "k8s/pods.md").read_text()
    assert (landed / "k8s/hits.md").read_text() == (before / "k8s/hits.md").read_text()


async def test_a_rerun_updates_the_other_note_when_the_user_wrote_in_one(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    client = TestClient(_app())
    clone = _clone(api, tmp_path, "mine")
    _commit_as_ada(clone, "k8s/hits.md", "# Hits\n")
    _add(client, realm, f"run_{first.id}", "k8s/pods.md")
    _add(client, realm, f"run_{first.id}", "k8s/hits.md")
    _git(clone, "pull", "--quiet", "origin", "main")
    mine = (
        (clone / "k8s/hits.md")
        .read_text()
        .replace("> **Prediction:**", "> My remark.\n> **Prediction:**")
    )
    _commit_as_ada(clone, "k8s/hits.md", mine)

    rerun = client.post(
        "/experiments/modulo-hits/runs?dailyLimit=5", headers=realm.headers()
    )
    landed = _clone(api, tmp_path, "landed")

    assert _sse(rerun.text)[-1][1]["code"] == "result_edited"
    assert (landed / "k8s/hits.md").read_text() == mine
    assert f"run_{first.id}" not in (landed / "k8s/pods.md").read_text()


async def test_undo_takes_a_result_out_when_the_user_deleted_the_earlier_one(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    second = await _ran_again(sessions, first)
    client = TestClient(_app())
    _add(client, realm, f"run_{first.id}", "k8s/pods.md")
    clone = _clone(api, tmp_path, "mine")
    mine = f"{PODS}\nMy new paragraph.\n"
    _commit_as_ada(clone, "k8s/pods.md", mine)

    _add(client, realm, f"run_{second.id}", "k8s/pods.md")
    _undo(client, realm, f"run_{second.id}", "k8s/pods.md")
    landed = _clone(api, tmp_path, "landed")

    assert (landed / "k8s/pods.md").read_text() == mine


async def test_adding_a_result_saves_its_code_when_the_run_never_did(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
    tmp_path: Path,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    clone = _clone(api, tmp_path, "mine")
    _git(clone, "rm", "-rq", "experiments/modulo-hits")
    _commit_as_ada(clone, "k8s/other.md", "# Other\n")
    client = TestClient(_app())

    added = _add(client, realm, f"run_{first.id}", "k8s/pods.md")
    landed = _clone(api, tmp_path, "landed")

    assert added.status_code == 200
    assert (landed / "experiments/modulo-hits/score.py").read_text() == SCORE


async def _hold(
    runtime: AgentRuntime, thread_id: UUID, run_id: UUID, release: threading.Event
) -> None:
    """Runs run_id on thread_id in the agent runtime until release is set"""

    async def run(_: RunContext) -> None:
        while not release.is_set():
            await asyncio.sleep(0.05)

    async with runtime.worker({"held": RunHandler(run)}, concurrency=1):
        await runtime.runs.create(thread_id, "held", run_id=run_id, input=b"")
        while not release.is_set():
            await asyncio.sleep(0.05)


def _running(client: TestClient, run_id: UUID) -> bool:
    """Whether the app's agent runtime runs run_id"""
    runtime = cast(FastAPI, client.app).state.runner.runtime
    page = client.portal.call(
        partial(runtime.runs.list, run_ids=[run_id], statuses=[RunStatus.running])
    )
    return bool(page.runs)


async def test_a_threads_experiments_are_listed_with_their_results(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    with database.begin() as connection:
        thread_id = connection.execute(
            text("SELECT thread_id FROM runs WHERE id = :id"), {"id": run_id}
        ).scalar_one()
    await create_experiment(
        sessions,
        **first.experiment.model_dump(exclude={"id", "created_at", "name"}),
        name="not-run-yet",
    )

    def listed(**claims: str) -> list[dict]:
        response = client.get(
            "/experiments",
            headers=realm.headers(**claims),
            params={"thread_id": str(thread_id)},
        )
        assert response.status_code == 200
        return response.json()

    release = threading.Event()
    with TestClient(_app()) as client:
        runtime = cast(FastAPI, client.app).state.runner.runtime
        held = client.portal.start_task_soon(_hold, runtime, thread_id, run_id, release)
        _until(lambda: _running(client, run_id))
        going = listed()
        release.set()
        held.result(10)
        ended = listed()
        other = listed(sub="0b7e1c2d-3f4a-4b5c-8d6e-7f8091a2b3c4")

    assert [(shown["name"], shown["verdict"]) for shown in going] == [
        ("modulo-hits", "supported"),
        ("not-run-yet", None),
    ]
    assert going[0]["codePath"] is None
    assert ended == [
        {
            "runId": str(run_id),
            "name": "modulo-hits",
            "claim": "Nine in ten numbers aren't multiples of ten.",
            "prediction": {
                "metric": "accuracy",
                "operator": ">=",
                "threshold": "0.8",
            },
            "run": f"run_{first.id}",
            "verdict": "supported",
            "result": {"accuracy": "0.9"},
            "durationMs": ended[0]["durationMs"],
            "codePath": "experiments/modulo-hits",
        }
    ]
    assert other == []


async def test_a_page_of_messages_brings_only_the_experiments_of_its_runs(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    run_id: UUID,
    realm: Realm,
    api: ZumiApiStandIn,
    local_e2b: LocalE2B,
):
    first = await _ran_by_the_agent(sessions, run_id, api)
    later = uuid7()
    with database.begin() as connection:
        thread_id = connection.execute(
            text(
                "UPDATE runs SET created_at = now() - interval '1 hour'"
                " RETURNING thread_id"
            )
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO runs (id, thread_id, client_id)"
                " VALUES (:run, :thread, 'zumi-channel')"
            ),
            {"thread": thread_id, "run": later},
        )
        connection.execute(
            text(
                "INSERT INTO messages"
                " (id, thread_id, run_id, role, content, created_at)"
                " SELECT gen_random_uuid(), thread_id, id, 'user', '\"Hi\"', created_at"
                " FROM runs"
            )
        )
    await create_experiment(
        sessions,
        **first.experiment.model_dump(exclude={"id", "created_at", "name", "run_id"}),
        name="later-one",
        run_id=later,
    )

    def listed(path: str, **page: object) -> list[dict]:
        return client.get(path, headers=realm.headers(), params=page).json()

    release = threading.Event()
    with TestClient(_app()) as client:
        runtime = cast(FastAPI, client.app).state.runner.runtime
        held = client.portal.start_task_soon(_hold, runtime, thread_id, later, release)
        _until(lambda: _running(client, later))
        [message] = listed(f"/threads/{thread_id}/messages", limit=1)
        latest = listed("/experiments", thread_id=thread_id, limit=1)
        older = listed("/experiments", thread_id=thread_id, before=message["createdAt"])
        release.set()
        held.result(10)

    assert [shown["name"] for shown in latest] == ["later-one"]
    assert [shown["name"] for shown in older] == ["modulo-hits"]
