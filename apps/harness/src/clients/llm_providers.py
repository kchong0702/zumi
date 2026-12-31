from typing import Literal

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

from src.core.config import Family, ModelGatewaySettings

PROVIDERS = {"claude": "anthropic", "glm": "gateway", "openai": "openai"}
"""The provider each model family runs on"""


def llm_provider(
    family: Family,
    name: str,
    *,
    reasoning_effort: Literal["low", "medium", "high"],
    max_tokens: int,
    gateway: ModelGatewaySettings,
) -> BaseChatModel:
    """The chat model for an exact model name of a family, writing at most max_tokens
    a call; claude and openai models reason at reasoning_effort and summarise it, glm
    goes through the gateway"""
    if PROVIDERS[family] == "anthropic":
        return ChatAnthropic(
            model_name=name,
            thinking={"type": "adaptive", "display": "summarized"},
            reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
        )
    if PROVIDERS[family] == "openai":
        return ChatOpenAI(
            model=name,
            use_responses_api=True,
            reasoning={"effort": reasoning_effort, "summary": "auto"},
            max_tokens=max_tokens,
        )
    if gateway.url is None or gateway.key is None:
        raise ValueError(
            f"{family} models need the gateway: set AIGW_BASE_URL and AIGW_API_KEY"
        )
    return ChatOpenAI(
        model=name,
        base_url=str(gateway.url),
        api_key=gateway.key,
        use_responses_api=False,
        stream_usage=True,
        max_tokens=max_tokens,
    )
