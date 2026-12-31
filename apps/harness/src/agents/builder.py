from collections.abc import Mapping, Sequence
from functools import partial

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import (
    BackendProtocol,
    CompositeBackend,
    FilesystemBackend,
    StateBackend,
)
from deepagents.graph import DeepAgentState
from deepagents.middleware.filesystem import FilesystemMiddleware, FsToolName
from deepagents.middleware.skills import SkillsMiddleware
from deepagents.middleware.subagents import SubAgent
from deepagents.middleware.summarization import create_summarization_middleware
from langchain.agents.middleware import (
    AgentMiddleware,
)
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


def build_agent(
    agent: Agent,
    *,
    model: BaseChatModel,
    recursion_limit: int | None,
    summarization_model: BaseChatModel | None = None,
    tools: Sequence[BaseTool] = (),
    skill_tools: Sequence[BaseTool] = (),
    middleware: Sequence[AgentMiddleware] = (),
    model_middleware: Sequence[AgentMiddleware] = (),
    subagents: Sequence[SubAgent] = (),
    routes: Mapping[str, BackendProtocol] = {},
    permissions: Sequence[FilesystemPermission] = (),
    context_schema: type | None = None,
    state_schema: type[DeepAgentState] | None = None,
    file_tools: Sequence[FsToolName] | None = None,
    prompt: str = "",
) -> CompiledStateGraph:
    """Builds a registered agent on model as a deep agent, its system prompt followed by
    prompt, offered skill_tools by skill, file_tools or every file tool, and
    summarizing on summarization_model"""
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
    files = (
        []
        if file_tools is None
        else [FilesystemMiddleware(backend=backend, tools=list(file_tools))]
    )

    built = create_deep_agent(
        model=model,
        tools=[described(tool, descriptions) for tool in tools],
        system_prompt="\n\n".join(
            filter(None, [read_prompt(agent.system_prompt), prompt])
        ),
        middleware=[
            *files,
            *(
                []
                if summarization_model is None
                else [create_summarization_middleware(summarization_model, backend)]
            ),
            *middleware,
            *model_middleware,
            *(
                [
                    SkillsMiddleware(
                        backend=skills,
                        sources=["/"],
                        tools=partial(
                            _skill_tool,
                            {
                                tool.name: described(tool, descriptions)
                                for tool in skill_tools
                            },
                        ),
                    )
                ]
                if agent.skills.is_dir()
                else []
            ),
        ],
        subagents=[
            {**subagent, "middleware": [*files, *subagent.get("middleware", [])]}
            for subagent in subagents
        ],
        permissions=rules,
        backend=backend,
        context_schema=context_schema,
        state_schema=state_schema,
        name=agent.name,
    )
    return built.with_config(recursion_limit=recursion_limit)
