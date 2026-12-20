from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StateBackend
from deepagents.backends.utils import validate_path
from deepagents.middleware.filesystem import (
    FilesystemMiddleware,
    _check_fs_permission,
)
from deepagents.middleware.skills import SkillsMiddleware
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT, SubAgent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from src.agents.prompt import read_prompt
from src.agents.registry import Agent

WIKI_PERMISSIONS = [
    FilesystemPermission(
        operations=["read", "write"],
        paths=["/wiki/**/.*", "/wiki/**/.*/**"],
        mode="deny",
    ),
    FilesystemPermission(
        operations=["write"],
        paths=[
            "/wiki/[sS][oO][uU][rR][cC][eE][sS]",
            "/wiki/[sS][oO][uU][rR][cC][eE][sS]/**",
            "/wiki/**/*.[sS][vV][gG]",
        ],
        mode="deny",
    ),
    FilesystemPermission(
        operations=["write"],
        paths=[
            "/wiki/[eE][xX][pP][eE][rR][iI][mM][eE][nN][tT][sS]",
            "/wiki/[eE][xX][pP][eE][rR][iI][mM][eE][nN][tT][sS]/**",
        ],
        mode="deny",
    ),
    FilesystemPermission(operations=["write"], paths=["/wiki/*/**"]),
]
"""What an agent may do in the wiki checkout at /wiki/: read and write no dot path,
write nothing in sources/ or experiments/ and no .svg file, in any case, nor a file
at /wiki/ itself, and write the rest"""


def wiki_writable(page: str) -> bool:
    """Whether an agent may write page, a path from the wiki's root, at that path"""
    path = f"/wiki/{page}"
    try:
        normal = validate_path(path) == path
    except ValueError:
        return False
    return normal and _check_fs_permission(WIKI_PERMISSIONS, "write", path) == "allow"


def described(tool: BaseTool, descriptions: Mapping[str, str]) -> BaseTool:
    """tool with the agent profile's description, when the profile has one for it"""
    if tool.name in descriptions:
        return tool.model_copy(update={"description": descriptions[tool.name]})
    return tool


def _skill_tool(tools: Mapping[str, BaseTool], name: str, _: Runtime) -> list[BaseTool]:
    """The skill tool called name, when the agent has one"""
    return [tools[name]] if name in tools else []


def build_agent(
    agent: Agent,
    *,
    model: BaseChatModel,
    recursion_limit: int,
    tools: Sequence[BaseTool] = (),
    skill_tools: Sequence[BaseTool] = (),
    middleware: Sequence[AgentMiddleware] = (),
    subagent_middleware: Sequence[AgentMiddleware] = (),
    subagents: Sequence[SubAgent] = (),
    checkpointer: BaseCheckpointSaver | None = None,
    wiki: Path | None = None,
) -> CompiledStateGraph:
    """Builds a registered agent on model as a deep agent that reads its skills, edits
    the folders of the wiki checkout at /wiki/ when given one and is offered skill_tools
    by skill, and
    whose general-purpose task subagent has the same files and skills and
    subagent_middleware, and whose subagents read its files and only the skills each
    names, offered skill_tools by skill, but write no file"""
    skills = FilesystemBackend(root_dir=agent.skills, virtual_mode=True)
    backend = CompositeBackend(
        default=skills,
        routes={
            "/conversation_history/": StateBackend(),
            **(
                {}
                if wiki is None
                else {"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)}
            ),
        },
    )
    descriptions = agent.profile.tool_description_overrides

    files = FilesystemMiddleware(
        backend=backend,
        tools=[
            "ls",
            "read_file",
            "glob",
            "grep",
            *([] if wiki is None else ["write_file", "edit_file"]),
        ],
    )
    read_files = FilesystemMiddleware(
        backend=backend, tools=["ls", "read_file", "glob", "grep"]
    )
    skill_tool = partial(
        _skill_tool, {tool.name: described(tool, descriptions) for tool in skill_tools}
    )
    skill_middleware = (
        [SkillsMiddleware(backend=skills, sources=["/"], tools=skill_tool)]
        if agent.skills.is_dir()
        else []
    )

    built = create_deep_agent(
        model=model,
        tools=[described(tool, descriptions) for tool in tools],
        system_prompt=read_prompt(agent.system_prompt),
        middleware=[files, *middleware, *skill_middleware],
        subagents=[
            {
                **GENERAL_PURPOSE_SUBAGENT,
                "middleware": [files, *subagent_middleware, *skill_middleware],
            },
            *(
                {
                    **subagent,
                    "middleware": [
                        read_files,
                        *subagent.get("middleware", []),
                        *(
                            [
                                SkillsMiddleware(
                                    backend=skills,
                                    sources=subagent["skills"],
                                    tools=skill_tool,
                                )
                            ]
                            if "skills" in subagent
                            else []
                        ),
                    ],
                }
                for subagent in subagents
            ),
        ],
        permissions=[
            *([] if wiki is None else WIKI_PERMISSIONS),
            FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"),
        ],
        backend=backend,
        checkpointer=checkpointer,
        name=agent.name,
    )
    return built.with_config(recursion_limit=recursion_limit)
