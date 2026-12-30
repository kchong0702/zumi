from collections.abc import Callable, Mapping, Sequence
from functools import cache, partial
from pathlib import Path

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import (
    BackendProtocol,
    CompositeBackend,
    FilesystemBackend,
    StateBackend,
)
from deepagents.middleware.skills import SkillsMiddleware
from deepagents.middleware.subagents import SubAgent
from deepagents.middleware.summarization import create_summarization_middleware
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelChoice,
    ModelFallbackMiddleware,
    ModelRetryMiddleware,
    ModelRouterMiddleware,
)
from langchain.agents.middleware._retry import default_retry_on
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from src.agents.chat_model_classifier import ChatModelClassifier
from src.agents.prompt import read_prompt
from src.agents.registry import Agent
from src.core.config import ModelRetrySettings, ModelRouterSettings, ModelSettings
from src.db.engine import BRIEF_DATABASE_ERRORS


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
    to agent's next model, new from model, ending the run once the last one fails; a
    brief database error is raised at once, for the agent runtime to run the run
    again"""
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
            retry_on=lambda error: (
                not isinstance(error, BRIEF_DATABASE_ERRORS) and default_retry_on(error)
            ),
            on_failure="error",
            backoff_factor=retry.backoff_factor,
            initial_delay=retry.initial_delay_s,
            max_delay=retry.max_delay_s,
        ),
    ]


@cache
def _route_question() -> str:
    """What the model router's classifier is asked to pick a model by"""
    return read_prompt(Path(__file__).with_name("model_router.md"))


def model_router_middleware(
    agent: Agent,
    model: Callable[..., BaseChatModel],
    router: ModelRouterSettings,
    classifier: Callable[[], BaseChatModel],
    models: Mapping[str, ModelSettings],
) -> list[AgentMiddleware]:
    """LangChain's router, which runs each run of agent on its choice, new from model,
    that classifier's model, one of models, picks; none while router is off or agent has
    no choices"""
    if not router.enabled or not agent.choices:
        return []
    return [
        ModelRouterMiddleware(
            choices={
                name: ModelChoice(
                    model(
                        choice.model,
                        reasoning_effort=agent.reasoning_effort,
                    ),
                    choice.criteria,
                )
                for name, choice in agent.choices.items()
            },
            instructions=_route_question(),
            classifier=ChatModelClassifier(
                model=router.classifier_model,
                provider=models[router.classifier_model].provider,
                chat_model=classifier(),
            ),
        )
    ]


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
) -> CompiledStateGraph:
    """Builds a registered agent on model as a deep agent that reads its skills and
    routes, writes only where permissions allow, and is offered skill_tools by skill; it
    and its subagents summarize their conversations on summarization_model, when given
    one"""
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
    summarization = (
        []
        if summarization_model is None
        else [create_summarization_middleware(summarization_model, backend)]
    )

    built = create_deep_agent(
        model=model,
        tools=[described(tool, descriptions) for tool in tools],
        system_prompt=read_prompt(agent.system_prompt),
        middleware=[
            *summarization,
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
