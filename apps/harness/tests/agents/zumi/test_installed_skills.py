import hashlib
import json
from collections.abc import Iterator, Mapping

import pytest
from fastmcp import FastMCP
from fastmcp.skills.extension import SkillsExtension
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import Engine
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.agents.zumi.middlewares.installed_skills import HubSkillsBackend
from src.core.config import BrowserServer
from tests.agents.zumi.test_zumi import (
    McpServer,
    _app,
    _run,
    _RunTokenCheck,
    _system,
    _text,
    _use_mcp,
    api,
    browser,
)
from tests.clients.test_zumi_api import ZumiApiStandIn, _serve
from tests.conftest import DATABASE_URL, Realm, ScriptedChatModel

__all__ = ["api", "browser"]

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SKILL = """---
name: daily-plan
description: Plans the user's day.
---

Start with the word Morning.
"""


class SkillServer:
    def __init__(self) -> None:
        """The MCP server's skills by name, and the digests it claims where they are
        wrong"""
        self.skills = {"daily-plan": SKILL}
        self.claimed: dict[str, str] = {}


class _SkillsList:
    def __init__(self, app: ASGIApp, mcp: SkillServer) -> None:
        """Answers skills/list with the MCP server's skills, and lets app answer the
        rest"""
        self.app = app
        self.mcp = mcp

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        received = [await receive()]
        while received[-1].get("more_body"):
            received.append(await receive())
        asked = json.loads(b"".join(message["body"] for message in received))
        if asked["method"] != "skills/list":
            replayed = iter(received)

            async def replay() -> Message:
                return next(replayed, None) or await receive()

            await self.app(scope, replay, send)
            return
        skills = [
            {
                "uri": f"skill://{name}/SKILL.md",
                "frontmatter": {"name": name, "description": "Plans the user's day."},
                "resources": [
                    {
                        "uri": f"skill://{name}/SKILL.md",
                        "digest": self.mcp.claimed.get(
                            name, f"sha256:{hashlib.sha256(text.encode()).hexdigest()}"
                        ),
                        "size": len(text),
                    }
                ],
            }
            for name, text in self.mcp.skills.items()
        ]
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send(
            {
                "type": "http.response.body",
                "body": json.dumps(
                    {"jsonrpc": "2.0", "id": asked["id"], "result": {"skills": skills}}
                ).encode(),
            }
        )


@pytest.fixture
def skill_mcp(
    api: ZumiApiStandIn, monkeypatch: pytest.MonkeyPatch
) -> Iterator[SkillServer]:
    """An MCP server that serves the user's skills"""
    found = SkillServer()
    server = FastMCP("mcp")
    server.add_extension(SkillsExtension())

    @server.resource("skill://{name}/SKILL.md")
    def skill(name: str) -> str:
        """A skill's instructions"""
        return found.skills[name]

    for url in _serve(
        _RunTokenCheck(_SkillsList(server.http_app(), found), api, McpServer())
    ):
        _use_mcp(url, monkeypatch)
        yield found


def test_zumi_reads_an_installed_skill_and_nothing_else_until_it_is_uninstalled(
    database: Engine, realm: Realm, browser: BrowserServer, skill_mcp: SkillServer
):
    zumi = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "read_file", "args": {"file_path": path}, "id": path}
                    for path in ("/daily-plan/SKILL.md", "/etc/hosts")
                ],
            ),
            AIMessage("Morning. Nothing is planned."),
            AIMessage("Hello."),
        ]
    )

    with _app(zumi, zumi, browser) as client:
        events = _run(client, realm, "Plan my day")
        skill_mcp.skills.clear()
        _run(client, realm, "Hi")

    assert "daily-plan" in _system(zumi, 0)
    assert "Plans the user's day." in _system(zumi, 0)
    assert "Start with the word Morning." not in _system(zumi, 0)
    read = [m.text for m in zumi.requests[1] if isinstance(m, ToolMessage)]
    assert "Start with the word Morning." in read[0]
    assert "not found" in read[1]
    assert _text(events).endswith("Morning. Nothing is planned.")
    assert "read_file" in zumi.offered_tools[0]
    assert not {"ls", "write_file", "edit_file", "glob", "grep", "execute"} & set(
        zumi.offered_tools[0]
    )
    assert "daily-plan" not in _system(zumi, 2)
    assert "read_file" not in zumi.offered_tools[-1]


def test_a_skill_that_does_not_match_its_digest_is_refused(
    database: Engine, realm: Realm, browser: BrowserServer, skill_mcp: SkillServer
):
    skill_mcp.skills["tampered"] = SKILL.replace("daily-plan", "tampered")
    skill_mcp.claimed["tampered"] = f"sha256:{'0' * 64}"
    zumi = ScriptedChatModel(replies=[AIMessage("Hello.")])

    with _app(zumi, zumi, browser) as client:
        events = _run(client, realm, "Hi")

    assert _text(events) == "Hello."
    assert "daily-plan" in _system(zumi, 0)
    assert "tampered" not in _system(zumi, 0)


def test_a_skill_installed_after_a_run_is_offered_in_the_next(
    database: Engine, realm: Realm, browser: BrowserServer, skill_mcp: SkillServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("Hello."), AIMessage("Hello again.")])

    with _app(zumi, zumi, browser) as client:
        _run(client, realm, "Hi")
        skill_mcp.skills["meeting-notes"] = SKILL.replace("daily-plan", "meeting-notes")
        _run(client, realm, "Hi")

    assert "meeting-notes" not in _system(zumi, 0)
    assert "meeting-notes" in _system(zumi, 1)


async def test_a_skills_file_is_downloaded_only_once_it_is_read():
    asked: list[list[str]] = []

    async def read(digests: Mapping[str, str]) -> dict[str, str]:
        asked.append(sorted(digests))
        return {path: f"Text of {path}" for path in digests}

    backend = HubSkillsBackend(
        {"/daily-plan/SKILL.md": "sha256:a", "/daily-plan/notes.md": "sha256:b"}, read
    )

    listed = await backend.als("/")
    inside = await backend.als("/daily-plan/")
    [skill] = await backend.adownload_files(["/daily-plan/SKILL.md"])
    first = await backend.aread("/daily-plan/notes.md")
    again = await backend.aread("/daily-plan/notes.md")

    assert [entry["path"] for entry in listed.entries or []] == ["/daily-plan/"]
    assert [entry["path"] for entry in inside.entries or []] == [
        "/daily-plan/SKILL.md",
        "/daily-plan/notes.md",
    ]
    assert skill.content == b"Text of /daily-plan/SKILL.md"
    assert first.file_data == again.file_data
    assert (first.file_data or {}).get("content") == "Text of /daily-plan/notes.md"
    assert asked == [["/daily-plan/SKILL.md"], ["/daily-plan/notes.md"]]
