from collections.abc import Callable, Mapping, Sequence
from functools import partial

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import (
    BackendProtocol,
    CompositeBackend,
    FilesystemBackend,
    StateBackend,
)
from deepagents.middleware.skills import SkillsMiddleware
from deepagents.middleware.subagents import SubAgent
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelFallbackMiddleware,
    ModelRetryMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from src.agents.prompt import read_prompt
from src.agents.registry import Agent
from src.core.config import ModelRetrySettings


def described(tool: BaseTool, descriptions: Mapping[str, str]) -> BaseTool:
    """tool with the agent profile's description, when the profile has one for it"""
    if tool.name in descriptions:
        return tool.model_copy(update={"description": descriptions[tool.name]})
    return tool


def _skill_tool(tools: Mapping[str, BaseTool], name: str, _: Runtime) -> list[BaseTool]:
    """The skill tool called name, when the agent has one"""
    return [tools[name]] if name in tools else []


def model_call_middleware(
    agent: Agent,
    model: Callable[..., BaseChatModel],
    retry: ModelRetrySettings,
) -> list[AgentMiddleware]:
    """LangChain's retry of agent's failed model call as retry says, then its fallback
    to agent's next model, new from model, ending the run once the last one fails"""
    return [
        *(
            [
                ModelFallbackMiddleware(
                    *(
                        model(
                            fallback,
                            reasoning_effort=agent.reasoning_effort,
                        )
                        for fallback in agent.fallbacks
                    )
                )
            ]
            if agent.fallbacks
            else []
        ),
        ModelRetryMiddleware(
            max_retries=retry.max_retries,
            on_failure="error",
            backoff_factor=retry.backoff_factor,
            initial_delay=retry.initial_delay_s,
            max_delay=retry.max_delay_s,
        ),
    ]


def build_agent(
    agent: Agent,
    *,
    model: BaseChatModel,
    recursion_limit: int | None,
    tools: Sequence[BaseTool] = (),
    skill_tools: Sequence[BaseTool] = (),
    middleware: Sequence[AgentMiddleware] = (),
    model_middleware: Sequence[AgentMiddleware] = (),
    subagents: Sequence[SubAgent] = (),
    routes: Mapping[str, BackendProtocol] = {},
    permissions: Sequence[FilesystemPermission] = (),
) -> CompiledStateGraph:
    """Builds a registered agent on model as a deep agent that reads its skills and
    routes, writes only where permissions allow, and is offered skill_tools by skill;
    its and its subagents' model calls go through model_middleware"""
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

    built = create_deep_agent(
        model=model,
        tools=[described(tool, descriptions) for tool in tools],
        system_prompt=read_prompt(agent.system_prompt),
        middleware=[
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
        subagents=list(subagents),
        permissions=rules,
        backend=backend,
        name=agent.name,
    )
    return built.with_config(recursion_limit=recursion_limit)
