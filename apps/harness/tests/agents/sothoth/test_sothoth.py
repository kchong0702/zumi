import re

import yaml
from fastapi.testclient import TestClient
from langchain.agents.middleware import ToolCallRequest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool

from src.agents import build_agent, load_agents
from src.agents.sothoth.tools import BROWSER_TOOLS
from src.app.app import create_app
from src.clients.mcp_hub import hub_tool_error
from src.core.config import get_settings
from tests.conftest import Realm, ScriptedChatModel

WIKI_TOOLS = {"search_wiki", "read_file", "write_file", "edit_file"}


def test_every_tool_the_prompts_name_is_one_sothoth_has_when_it_reads_them():
    agent = load_agents(get_settings().agents)["sothoth"]
    included = set()

    for skill in agent.skills.glob("*/SKILL.md"):
        _, frontmatter, body = skill.read_text().split("---", 2)
        listed = set(
            yaml.safe_load(frontmatter)
            .get("metadata", {})
            .get("include_tools", "")
            .split()
        )
        assert set(re.findall(r"`(\w+)`", body)) <= BROWSER_TOOLS | listed | {
            "fetch_source",
            "reuse_source",
            *WIKI_TOOLS,
        }
        included |= listed

    assert set(re.findall(r"`(\w+)`", agent.system_prompt.read_text())) <= (
        BROWSER_TOOLS | {"fetch_source", "reuse_source"}
    )
    assert included == {
        "web_search",
        "write_quiz",
        "mark_quiz",
        "declare_experiment",
        "run_experiment",
        "find_images",
        "save_image",
        "draw_diagram",
    }


def test_find_sources_quotes_the_error_a_hub_call_that_fails_gives():
    agent = load_agents(get_settings().agents)["sothoth"]
    failed = hub_tool_error(
        RuntimeError("Client error '401 Unauthorized'"),
        ToolCallRequest(
            tool_call={"name": "web_search", "args": {}, "id": "call-1"},
            tool=None,
            state={},
            runtime=None,
        ),
    )

    assert (
        failed.removesuffix("Client error '401 Unauthorized'") + "…"
        in (agent.skills / "find-sources" / "SKILL.md").read_text()
    )


@tool
def web_search(query: str) -> str:
    """Stands in for the hub's web_search"""
    return "No results."


async def test_sothoth_gets_web_search_only_once_it_reads_find_sources():
    settings = get_settings()
    agent = load_agents(settings.agents)["sothoth"]
    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"file_path": "/find-sources/SKILL.md"},
                        "id": "call-1",
                    }
                ],
            ),
            AIMessage("Ready to search."),
        ]
    )

    await build_agent(
        agent,
        skill_tools=[web_search],
        model=model,
        recursion_limit=settings.recursion_limit,
    ).ainvoke({"messages": [HumanMessage("Find papers on GUI agents.")]})

    assert "find-sources" in model.requests[0][0].text
    assert "web_search" not in model.offered_tools[0]
    assert "web_search" in model.offered_tools[1]


def test_the_app_serves_sothoth_over_ag_ui(realm: Realm):
    response = TestClient(create_app()).post(
        "/sothoth", headers=realm.headers(), json={"messages": "hi"}
    )

    assert response.status_code == 422
    assert {error["loc"][-1] for error in response.json()["detail"]} >= {
        "threadId",
        "runId",
    }
