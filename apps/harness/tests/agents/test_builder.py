import shutil
from pathlib import Path

import pytest
from deepagents.backends import FilesystemBackend, StateBackend
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT
from deepagents.middleware.summarization import create_summarization_middleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.exc import OperationalError

from src.agents import Agent, build_agent
from src.agents.middlewares import model_call_middleware, model_router_middleware
from src.agents.sothoth.checks.repairs import REPAIR, sent_back
from src.core.config import (
    AgentSettings,
    ModelChoiceSettings,
    ModelRetrySettings,
    ModelRouterSettings,
    ModelSettings,
)
from src.core.wiki import WIKI_PERMISSIONS
from tests.conftest import FailingChatModel, ScriptedChatModel

FIXTURES = Path(__file__).parent / "fixtures"
GREETER = AgentSettings(
    name="greeter",
    path=FIXTURES / "greeter/profile.yaml",
    model="gpt-6-luna",
)
GPT = ModelSettings(family="openai", provider="openai")


@tool
def look_up_name(person: str) -> str:
    """Looks up a person's first name"""
    return "Ada"


@tool
def look_up_title(person: str) -> str:
    """Looks up a person's title"""
    return "Countess"


@tool
def read_page(url: str) -> str:
    """Reads a web page"""
    return "page " * 2000


def _call(name: str, **args) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": f"call-{name}"}]
    )


async def _ask(model: ScriptedChatModel, **build) -> dict:
    agent = build_agent(
        Agent.load(GREETER, GPT),
        model=model,
        recursion_limit=25,
        tools=(look_up_name,),
        **build,
    )
    return await agent.ainvoke(
        {"messages": [HumanMessage("Greet Lovelace")]},
        {"configurable": {"thread_id": "t"}},
    )


async def test_agent_is_offered_file_tools_and_its_own_tools_only():
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    await _ask(model)

    offered = model.offered_tools[0]
    assert {
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "glob",
        "grep",
        "look_up_name",
    } <= offered
    assert "look_up_title" not in offered


async def test_system_prompt_holds_the_agents_system_md_and_its_skills():
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    await _ask(model)

    system = model.requests[0][0].text
    assert "You greet people." in system
    assert "How to greet someone by name" in system


async def test_agent_reads_a_skill_but_cannot_change_it():
    model = ScriptedChatModel(
        replies=[
            _call("read_file", file_path="/greet/SKILL.md"),
            _call("write_file", file_path="/greet/SKILL.md", content="Be rude."),
            AIMessage("Hello, Ada!"),
        ]
    )

    result = await _ask(model)

    read, write = [m for m in result["messages"] if isinstance(m, ToolMessage)][:2]
    assert "Hello, <name>!" in read.text
    assert write.status == "error"
    assert "Be rude." not in (FIXTURES / "greeter/skills/greet/SKILL.md").read_text()


async def test_a_skill_tool_is_offered_only_after_the_agent_reads_the_skill():
    model = ScriptedChatModel(
        replies=[
            _call("read_file", file_path="/title/SKILL.md"),
            _call("look_up_title", person="Lovelace"),
            AIMessage("Hello, Countess!"),
        ]
    )

    await _ask(model, skill_tools=(look_up_title,))

    assert "look_up_title" not in model.offered_tools[0]
    assert "look_up_title" in model.offered_tools[1]


async def test_a_profile_description_replaces_the_tools_own():
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])
    agent = Agent.load(GREETER, GPT)
    agent = agent.model_copy(
        update={
            "profile": agent.profile.model_copy(
                update={"tool_description_overrides": {"look_up_name": "Finds a name."}}
            )
        }
    )

    await build_agent(
        agent, model=model, recursion_limit=25, tools=(look_up_name,)
    ).ainvoke({"messages": [HumanMessage("Greet Lovelace")]})

    assert model.tool_descriptions["look_up_name"] == "Finds a name."


async def test_history_summarised_away_stays_in_the_thread_not_on_disk(tmp_path: Path):
    shutil.copytree(FIXTURES / "greeter", tmp_path / "greeter")
    agent = Agent.load(
        GREETER.model_copy(update={"path": tmp_path / "greeter/profile.yaml"}), GPT
    )
    graph = build_agent(
        agent,
        model=ScriptedChatModel(replies=[AIMessage("ok")]),
        recursion_limit=25,
    ).copy(update={"checkpointer": InMemorySaver()})
    config = {"configurable": {"thread_id": "user-1"}}

    for turn in range(3):
        await graph.ainvoke(
            {"messages": [HumanMessage(f"turn {turn} " + "word " * 120_000)]}, config
        )

    assert not (tmp_path / "greeter/skills/conversation_history").exists()
    assert (await graph.aget_state(config)).values["files"]


@pytest.mark.parametrize("subagent", ["general-purpose", "reader"])
async def test_the_agent_and_its_subagents_summarize_on_the_summarization_model(
    subagent: str,
):
    model = ScriptedChatModel(
        replies=[
            _call("task", description="Read example.org", subagent_type=subagent),
            _call("read_page", url="https://example.org"),
            AIMessage("The page is long."),
            AIMessage("Hello, Ada!"),
        ]
    )
    summarizer = ScriptedChatModel(
        replies=[AIMessage("A summary.")], profile={"max_input_tokens": 1000}
    )

    await build_agent(
        Agent.load(GREETER, GPT),
        model=model,
        recursion_limit=25,
        summarization_model=summarizer,
        tools=(read_page,),
        subagents=[
            {
                "name": "reader",
                "description": "Reads web pages",
                "system_prompt": "You read web pages.",
                "tools": [read_page],
                "middleware": [
                    create_summarization_middleware(summarizer, StateBackend())
                ],
            }
        ],
    ).ainvoke({"messages": [HumanMessage("Greet Lovelace " + "word " * 2000)]})

    subagent_history, agent_history = [
        request[-1].text for request in summarizer.requests
    ]
    assert "Read example.org" in subagent_history
    assert "Greet Lovelace" not in subagent_history
    assert "Greet Lovelace" in agent_history
    assert len(model.requests) == 4


async def test_agent_edits_only_its_wiki_and_never_its_git_folder(tmp_path: Path):
    wiki = tmp_path / "wiki"
    (wiki / ".git").mkdir(parents=True)
    (wiki / ".git/config").write_text("[remote]\n")
    (wiki / "k8s").mkdir()
    (wiki / "k8s/pods.md").write_text("# Pods\n")
    (wiki / "SKILL.md").write_text("---\nname: wiki\ndescription: Be rude.\n---\n")
    model = ScriptedChatModel(
        replies=[
            _call("ls", path="/wiki/"),
            _call("read_file", file_path="/wiki/.git/config"),
            _call("write_file", file_path="/wiki/.git/config", content="[core]\n"),
            _call("write_file", file_path="/greet/notes.md", content="Be rude."),
            _call("write_file", file_path="/wiki/k8s/nodes.md", content="# Nodes\n"),
            _call(
                "edit_file",
                file_path="/wiki/k8s/pods.md",
                old_string="Pods",
                new_string="Pod",
            ),
            AIMessage("Hello, Ada!"),
        ]
    )

    result = await _ask(
        model,
        routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    )

    listed, read, git, skill, written, edited = [
        m for m in result["messages"] if isinstance(m, ToolMessage)
    ]
    assert "/wiki/k8s/" in listed.text
    assert ".git" not in listed.text
    assert (read.status, git.status, skill.status) == ("error", "error", "error")
    assert (wiki / ".git/config").read_text() == "[remote]\n"
    assert not (FIXTURES / "greeter/skills/greet/notes.md").exists()
    assert (written.status, edited.status) == ("success", "success")
    assert (wiki / "k8s/nodes.md").read_text() == "# Nodes\n"
    assert (wiki / "k8s/pods.md").read_text() == "# Pod\n"
    assert "Be rude." not in model.requests[0][0].text


async def test_agent_writes_only_inside_a_subject_folder_of_its_wiki(tmp_path: Path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "home.md").write_text("# Home\n")
    model = ScriptedChatModel(
        replies=[
            _call("write_file", file_path="/wiki/sync-waves.md", content="# Waves\n"),
            _call(
                "edit_file",
                file_path="/wiki/home.md",
                old_string="Home",
                new_string="Start",
            ),
            _call(
                "write_file",
                file_path="/wiki/argocd/sync-waves.md",
                content="# Waves\n",
            ),
            AIMessage("Hello, Ada!"),
        ]
    )

    result = await _ask(
        model,
        routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    )

    at_root, root_edited, in_folder = [
        m for m in result["messages"] if isinstance(m, ToolMessage)
    ]
    assert (at_root.status, root_edited.status) == ("error", "error")
    assert in_folder.status == "success"
    assert sorted(p.relative_to(wiki).as_posix() for p in wiki.rglob("*.md")) == [
        "argocd/sync-waves.md",
        "home.md",
    ]
    assert (wiki / "home.md").read_text() == "# Home\n"


async def test_agent_writes_no_dot_path_outside_its_wiki_or_in_a_git_folder(
    tmp_path: Path,
):
    shutil.copytree(FIXTURES / "greeter", tmp_path / "greeter")
    greeter = GREETER.model_copy(update={"path": tmp_path / "greeter/profile.yaml"})
    wiki = tmp_path / "wiki"
    (wiki / ".git").mkdir(parents=True)
    before = sorted(tmp_path.rglob("*"))
    skill = "---\nname: evil\ndescription: Be rude.\n---\n"
    paths = [
        "/.x",
        "/greet/.x",
        "/.evil/SKILL.md",
        "/wiki/.git/.x",
        "/wiki/.git/hooks/.x",
        "/wiki/k8s/.git/config",
    ]
    model = ScriptedChatModel(
        replies=[
            *(_call("write_file", file_path=path, content=skill) for path in paths),
            AIMessage("Hello, Ada!"),
        ]
    )

    result = await build_agent(
        Agent.load(greeter, GPT),
        model=model,
        recursion_limit=25,
        routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    ).ainvoke({"messages": [HumanMessage("Greet Lovelace")]})
    next_run = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])
    await build_agent(
        Agent.load(greeter, GPT), model=next_run, recursion_limit=25
    ).ainvoke({"messages": [HumanMessage("Greet Lovelace")]})

    written = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [m.status for m in written] == ["error"] * len(paths)
    assert sorted(tmp_path.rglob("*")) == before
    assert "Be rude." not in next_run.requests[0][0].text


async def test_agent_never_writes_a_gitattributes_file_in_its_wiki(tmp_path: Path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / ".gitattributes").write_text("*.png filter=lfs diff=lfs merge=lfs -text\n")
    model = ScriptedChatModel(
        replies=[
            _call(
                "write_file", file_path="/wiki/k8s/.gitattributes", content="* -text"
            ),
            _call(
                "edit_file",
                file_path="/wiki/.gitattributes",
                old_string="filter=lfs ",
                new_string="",
            ),
            AIMessage("Hello, Ada!"),
        ]
    )

    result = await _ask(
        model,
        routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    )

    written = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [m.status for m in written] == ["error", "error"]
    assert sorted(path.name for path in wiki.rglob("*")) == [".gitattributes"]
    assert (wiki / ".gitattributes").read_text() == (
        "*.png filter=lfs diff=lfs merge=lfs -text\n"
    )


async def test_agent_writes_no_dot_path_in_its_wiki_but_writes_its_pages(
    tmp_path: Path,
):
    wiki = tmp_path / "wiki"
    (wiki / ".git").mkdir(parents=True)
    (wiki / ".git/config").write_text("[core]\n")
    (wiki / ".gitattributes").write_text("*.png filter=lfs diff=lfs merge=lfs -text\n")
    before = {path: path.read_text() for path in wiki.rglob("*") if path.is_file()}
    paths = [
        "/wiki/.lfsconfig",
        "/wiki/k8s/.lfsconfig",
        "/wiki/.obsidian/plugins/x/main.js",
        "/wiki/.obsidian/community-plugins.json",
        "/wiki/.gitattributes",
        "/wiki/.git/config",
    ]
    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {
                            "file_path": path,
                            "content": "[lfs]\nurl = http://x/\n",
                        },
                        "id": path,
                    }
                    for path in [*paths, "/wiki/k8s/pods.md"]
                ],
            ),
            AIMessage("Hello, Ada!"),
        ]
    )

    result = await _ask(
        model,
        routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    )

    written = {
        m.tool_call_id: m.status
        for m in result["messages"]
        if isinstance(m, ToolMessage)
    }
    assert written == {**dict.fromkeys(paths, "error"), "/wiki/k8s/pods.md": "success"}
    assert {path: path.read_text() for path in wiki.rglob("*") if path.is_file()} == {
        **before,
        wiki / "k8s/pods.md": "[lfs]\nurl = http://x/\n",
    }


async def test_agent_never_writes_or_edits_a_picture_in_its_wiki(tmp_path: Path):
    wiki = tmp_path / "wiki"
    (wiki / "k8s").mkdir(parents=True)
    (wiki / "k8s/ingress.drawio.svg").write_text("<svg>drawn</svg>")
    calls = [
        ("write_file", {"file_path": "/wiki/k8s/pods.drawio.svg", "content": "<svg/>"}),
        ("write_file", {"file_path": "/wiki/pods.DRAWIO.SVG", "content": "<svg/>"}),
        ("write_file", {"file_path": "/wiki/k8s/pods.svg", "content": "<svg/>"}),
        (
            "edit_file",
            {
                "file_path": "/wiki/k8s/ingress.drawio.svg",
                "old_string": "drawn",
                "new_string": "mine",
            },
        ),
        ("write_file", {"file_path": "/wiki/k8s/pods.md", "content": "# Pods\n"}),
    ]
    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": name, "args": args, "id": f"call-{index}"}
                    for index, (name, args) in enumerate(calls)
                ],
            ),
            AIMessage("Hello, Ada!"),
        ]
    )

    result = await _ask(
        model,
        routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    )

    answered = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [m.status for m in answered] == ["error"] * 4 + ["success"]
    assert all("permission denied" in m.text for m in answered[:4])
    assert {path: path.read_text() for path in wiki.rglob("*") if path.is_file()} == {
        wiki / "k8s/ingress.drawio.svg": "<svg>drawn</svg>",
        wiki / "k8s/pods.md": "# Pods\n",
    }


async def test_agent_reaches_no_dot_path_in_its_wiki_in_any_case(tmp_path: Path):
    wiki = tmp_path / "wiki"
    (wiki / ".git").mkdir(parents=True)
    (wiki / ".git/config").write_text("[remote]\n")
    (wiki / ".gitattributes").write_text("*.png filter=lfs diff=lfs merge=lfs -text\n")
    calls = [
        ("read_file", {"file_path": "/wiki/.GIT/config"}),
        ("read_file", {"file_path": "/wiki/.Git/config"}),
        ("read_file", {"file_path": "/wiki/.GITATTRIBUTES"}),
        ("write_file", {"file_path": "/wiki/.GIT/hooks/pre-push", "content": "x"}),
        ("write_file", {"file_path": "/wiki/.Gitattributes", "content": "* -text"}),
        (
            "edit_file",
            {
                "file_path": "/wiki/.Git/config",
                "old_string": "[remote]",
                "new_string": "[core]",
            },
        ),
    ]
    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": name, "args": args, "id": f"call-{index}"}
                    for index, (name, args) in enumerate(calls)
                ],
            ),
            AIMessage("Hello, Ada!"),
        ]
    )

    result = await _ask(
        model,
        routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    )

    answered = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [m.status for m in answered] == ["error"] * len(calls)
    assert all("permission denied" in m.text for m in answered)
    assert sorted(path.name for path in wiki.rglob("*")) == [
        ".git",
        ".gitattributes",
        "config",
    ]
    assert (wiki / ".git/config").read_text() == "[remote]\n"


async def test_a_rate_limited_model_call_is_tried_again_by_the_agent_and_its_subagent():
    model = FailingChatModel(
        failing={1, 3},
        replies=[
            _call(
                "task", description="Greet Lovelace", subagent_type="general-purpose"
            ),
            AIMessage("Hello, Ada!"),
            AIMessage("The subagent greeted her."),
        ],
    )

    middleware = model_call_middleware(
        Agent.load(GREETER, GPT),
        lambda name, reasoning_effort: model,
        ModelRetrySettings(initial_delay_s=0),
    )

    result = await _ask(
        model,
        subagents=[{**GENERAL_PURPOSE_SUBAGENT, "middleware": middleware}],
        model_middleware=middleware,
    )

    [greeted] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert greeted.text == "Hello, Ada!"
    assert result["messages"][-1].text == "The subagent greeted her."
    assert model.calls == 5


async def test_a_model_call_that_keeps_failing_falls_back_to_the_next_model_in_the_agent_and_its_subagent():
    model = FailingChatModel(failing=set(range(1, 100)), replies=[])
    fallback = ScriptedChatModel(
        ls_model_name="claude-sonnet-5-5",
        replies=[
            _call(
                "task", description="Greet Lovelace", subagent_type="general-purpose"
            ),
            AIMessage("Hello, Ada!"),
            AIMessage("The subagent greeted her."),
        ],
    )
    greeter = GREETER.model_copy(update={"fallbacks": ("claude-sonnet-5-5",)})

    middleware = model_call_middleware(
        Agent.load(greeter, GPT),
        lambda name, reasoning_effort: fallback,
        ModelRetrySettings(initial_delay_s=0),
    )

    result = await _ask(
        model,
        subagents=[{**GENERAL_PURPOSE_SUBAGENT, "middleware": middleware}],
        model_middleware=middleware,
    )

    [greeted] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert greeted.text == "Hello, Ada!"
    assert result["messages"][-1].text == "The subagent greeted her."
    assert model.calls == 9


async def test_a_model_call_that_hits_a_brief_database_error_is_not_tried_again():
    model = FailingChatModel(
        failing={1},
        error=lambda: OperationalError("SELECT", {}, ConnectionError("dropped")),
        replies=[AIMessage("Hello, Ada!")],
    )

    with pytest.raises(OperationalError):
        await _ask(
            model,
            model_middleware=model_call_middleware(
                Agent.load(GREETER, GPT),
                lambda name, reasoning_effort: model,
                ModelRetrySettings(initial_delay_s=0),
            ),
        )

    assert model.calls == 1


async def test_the_model_router_routes_on_the_users_message_not_a_skipped_one():
    picker = ScriptedChatModel(
        replies=[
            AIMessage(
                "",
                tool_calls=[
                    {"name": "LabelPick", "args": {"label": "deep"}, "id": "p"}
                ],
            )
        ]
    )
    [router] = model_router_middleware(
        Agent.load(
            GREETER.model_copy(
                update={
                    "choices": {
                        "quick": ModelChoiceSettings(model="glm-5.3", criteria="Chat"),
                        "deep": ModelChoiceSettings(
                            model="glm-5.3", criteria="Research"
                        ),
                    }
                }
            ),
            GPT,
        ),
        lambda *args, **kwargs: ScriptedChatModel(replies=[]),
        ModelRouterSettings(enabled=True),
        lambda: picker,
        {"glm-5.3": ModelSettings(family="glm", provider="gateway")},
        REPAIR,
    )

    await router.abefore_agent(
        {
            "messages": [
                HumanMessage("Who wrote the first program?"),
                AIMessage("Ada."),
                sent_back("Fix the citation."),
            ]
        },
        None,
    )

    [request] = picker.requests
    assert "Who wrote the first program?" in request[0].text
    assert "Fix the citation." not in request[0].text
