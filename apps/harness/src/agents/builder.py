from collections.abc import Mapping, Sequence
from functools import partial

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import (
    BackendProtocol,
    CompositeBackend,
    FilesystemBackend,
    StateBackend,
)
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.skills import SkillsMiddleware
from deepagents.middleware.subagents import SubAgent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from src.agents.prompt import read_prompt
from src.agents.registry import Agent


def described(tool: BaseTool, descriptions: Mapping[str, str]) -> BaseTool:
    """tool with the agent profile's description, when the profile has one for it"""
    if tool.name in descriptions:
        return tool.model_copy(update={"description": descriptions[tool.name]})
    return tool


def _skill_tool(tools: Mapping[str, BaseTool], name: str, _: Runtime) -> list[BaseTool]:
    """The skill tool called name, when the agent has one"""
    return [tools[name]] if name in tools else []


def _files(
    backend: BackendProtocol, rules: Sequence[FilesystemPermission]
) -> FilesystemMiddleware:
    """The file tools, with write_file and edit_file only when a rule allows a write"""
    writes = any(rule.mode == "allow" and "write" in rule.operations for rule in rules)
    return FilesystemMiddleware(
        backend=backend,
        tools=[
            "ls",
            "read_file",
            "glob",
            "grep",
            *(["write_file", "edit_file"] if writes else []),
        ],
    )


def build_agent(
    agent: Agent,
    *,
    model: BaseChatModel,
    recursion_limit: int | None,
    tools: Sequence[BaseTool] = (),
    skill_tools: Sequence[BaseTool] = (),
    middleware: Sequence[AgentMiddleware] = (),
    subagents: Sequence[SubAgent] = (),
    routes: Mapping[str, BackendProtocol] = {},
    permissions: Sequence[FilesystemPermission] = (),
) -> CompiledStateGraph:
    """Builds a registered agent on model as a deep agent that reads its skills and
    routes, writes only where permissions allow, and is offered skill_tools by skill"""
    skills = FilesystemBackend(root_dir=agent.skills, virtual_mode=True)
    backend = CompositeBackend(
        default=skills,
        routes={"/conversation_history/": StateBackend(), **routes},
    )
    descriptions = agent.profile.tool_description_overrides
    rules = [
        *permissions,
        FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"),
    ]
    skill_tool = partial(
        _skill_tool, {tool.name: described(tool, descriptions) for tool in skill_tools}
    )

    built = create_deep_agent(
        model=model,
        tools=[described(tool, descriptions) for tool in tools],
        system_prompt=read_prompt(agent.system_prompt),
        middleware=[
            _files(backend, rules),
            *middleware,
            *(
                [SkillsMiddleware(backend=skills, sources=["/"], tools=skill_tool)]
                if agent.skills.is_dir()
                else []
            ),
        ],
        subagents=[
            {
                **subagent,
                "middleware": [
                    _files(backend, subagent.get("permissions", rules)),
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
        ],
        permissions=rules,
        backend=backend,
        name=agent.name,
    )
    return built.with_config(recursion_limit=recursion_limit)
