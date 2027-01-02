from collections.abc import Mapping

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

from src.core.config import ModelGatewaySettings, ModelSettings, ReasoningEffort


def llm_provider(
    name: str,
    *,
    models: Mapping[str, ModelSettings],
    reasoning_effort: ReasoningEffort,
    gateway: ModelGatewaySettings,
    max_tokens: int | None = None,
    max_retries: int = 2,
) -> BaseChatModel:
    """The chat model called name in models, writing at most max_tokens a call, or its
    own max_tokens for None; anthropic and openai models reason at reasoning_effort and
    summarise it"""
    model = models[name]
    max_tokens = max_tokens or model.max_tokens

    if model.provider == "anthropic":
        return ChatAnthropic(
            model_name=name,
            thinking={"type": "adaptive", "display": "summarized"},
            reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
            max_retries=max_retries,
        )

    if model.provider == "openai":
        return ChatOpenAI(
            model=name,
            use_responses_api=True,
            reasoning={"effort": reasoning_effort, "summary": "auto"},
            max_tokens=max_tokens,
            max_retries=max_retries,
        )

    if gateway.url is None or gateway.key is None:
        raise ValueError(
            f"{name} needs the gateway: set AIGW_BASE_URL and AIGW_API_KEY"
        )
    return ChatOpenAI(
        model=name,
        base_url=str(gateway.url),
        api_key=gateway.key,
        use_responses_api=False,
        stream_usage=True,
        max_tokens=max_tokens,
        max_retries=max_retries,
    )
