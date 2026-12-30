from collections.abc import Callable

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelFallbackMiddleware,
    ModelRetryMiddleware,
)
from langchain.agents.middleware._retry import default_retry_on
from langchain_core.language_models import BaseChatModel

from src.agents.registry import Agent
from src.core.config import ModelRetrySettings
from src.db.engine import BRIEF_DATABASE_ERRORS


def model_retry_middleware(retry: ModelRetrySettings) -> ModelRetryMiddleware:
    """LangChain's retry of a failed model call as retry says, ending the run once
    the last try fails; a brief database error is raised at once, for the agent
    runtime to run the run again"""
    return ModelRetryMiddleware(
        max_retries=retry.max_retries,
        retry_on=lambda error: (
            not isinstance(error, BRIEF_DATABASE_ERRORS) and default_retry_on(error)
        ),
        on_failure="error",
        backoff_factor=retry.backoff_factor,
        initial_delay=retry.initial_delay_s,
        max_delay=retry.max_delay_s,
    )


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
        model_retry_middleware(retry),
    ]
