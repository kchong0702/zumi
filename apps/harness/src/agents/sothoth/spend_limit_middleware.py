from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime, time
from itertools import chain
from typing import Any, NotRequired, override
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata, add_usage
from langchain_core.outputs import ChatGeneration, LLMResult
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import SpendSettings
from src.features.runs.repository import list_model_usage, list_tool_usage

SPEND_REACHED = "You reached today's research spend limit"
"""What starts the research agent's answer when the user's spend today reached the
limit"""


def priced(
    settings: SpendSettings, model: str | None, input_tokens: int, output_tokens: int
) -> float:
    """The US dollars model's input_tokens and output_tokens cost at [spend.prices],
    nothing for a model with no price"""
    price = settings.prices.get(model or "")
    if price is None:
        return 0
    return (
        input_tokens * price.input_usd_per_mtok
        + output_tokens * price.output_usd_per_mtok
    ) / 1_000_000


def tool_provider(artifact: object) -> str | None:
    """The provider an MCP tool's artifact names in its structured content"""
    if not isinstance(artifact, Mapping):
        return None
    content = artifact.get("structured_content")
    provider = content.get("provider") if isinstance(content, Mapping) else None
    return provider if isinstance(provider, str) else None


async def spent_today(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, settings: SpendSettings
) -> float:
    """The US dollars the runs user_id created since midnight UTC spent on models and
    paid providers' tool calls, as they were recorded when each ended"""
    since = datetime.combine(datetime.now(UTC).date(), time(), UTC)

    input_tokens: Counter[str | None] = Counter()
    output_tokens: Counter[str | None] = Counter()
    for usage in await list_model_usage(sessions, user_id, since):
        input_tokens[usage.model] += usage.input_tokens
        output_tokens[usage.model] += usage.output_tokens

    calls: Counter[str | None] = Counter()
    for usage in await list_tool_usage(sessions, user_id, since):
        calls[usage.provider] += usage.calls

    return sum(
        priced(settings, model, tokens, output_tokens[model])
        for model, tokens in input_tokens.items()
    ) + sum(
        count * settings.tool_prices.get(provider or "", 0)
        for provider, count in calls.items()
    )


class SpendCounter(AsyncCallbackHandler):
    def __init__(self) -> None:
        """Counts the tokens every model call under the runs it is a callback of read
        and wrote, by the model's name, and the tool calls each provider answered"""
        super().__init__()
        self._models: dict[UUID, str | None] = {}
        """The model of each call still running"""

        self.tokens: dict[str | None, UsageMetadata] = {}
        """The tokens each model read and wrote"""

        self.calls: dict[str, int] = {}
        """The tool calls each provider answered"""

    @override
    async def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Notes the call's model"""
        model = (metadata or {}).get("ls_model_name")
        self._models[run_id] = model if isinstance(model, str) else None

    @override
    async def on_llm_end(
        self, response: LLMResult, *, run_id: UUID, **kwargs: Any
    ) -> None:
        """Adds the tokens the model reported for the call"""
        model = self._models.pop(run_id, None)
        for generation in chain.from_iterable(response.generations):
            if (
                isinstance(generation, ChatGeneration)
                and isinstance(generation.message, AIMessage)
                and generation.message.usage_metadata is not None
            ):
                self.tokens[model] = add_usage(
                    self.tokens.get(model), generation.message.usage_metadata
                )

    @override
    async def on_llm_error(
        self, error: BaseException, *, run_id: UUID, **kwargs: Any
    ) -> None:
        """Forgets the failed call"""
        self._models.pop(run_id, None)

    @override
    async def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        """Counts the call when its result names the provider that answered it"""
        provider = (
            tool_provider(output.artifact) if isinstance(output, ToolMessage) else None
        )
        if provider is not None:
            self.calls[provider] = self.calls.get(provider, 0) + 1

    def usd(self, settings: SpendSettings) -> float:
        """The US dollars the counted tokens cost at [spend.prices], and the counted
        tool calls at [spend.tool_prices]"""
        return sum(
            priced(settings, model, tokens["input_tokens"], tokens["output_tokens"])
            for model, tokens in self.tokens.items()
        ) + sum(
            calls * settings.tool_prices.get(provider, 0)
            for provider, calls in self.calls.items()
        )


class SpendLimitState(AgentState):
    refresh: NotRequired[str | None]
    """The source a refresh run refreshes, by its id, none in a research call"""

    answered_in_code: NotRequired[bool]
    """Whether code wrote the research call's answer, which the completion gate then
    leaves as it is"""


class SpendLimitMiddleware(AgentMiddleware[SpendLimitState]):
    state_schema = SpendLimitState

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        user_id: UUID,
        settings: SpendSettings,
    ) -> None:
        """Refuses to start research for user_id once their runs spent [spend]
        daily_usd since midnight UTC"""
        super().__init__()
        self._sessions = sessions
        """Sessions on the harness's tables, which hold each run's tokens"""

        self._user_id = user_id
        """The user the research is for"""

        self._settings = settings
        """The day's limit and each model's price"""

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_agent(
        self, state: SpendLimitState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends a research call, but not a refresh run, before any model call with an
        answer code wrote once the user's spend today reached the limit"""
        if state.get("refresh") is not None:
            return None
        if (
            await spent_today(self._sessions, self._user_id, self._settings)
            < self._settings.daily_usd
        ):
            return None
        return {
            "messages": [
                AIMessage(
                    f"{SPEND_REACHED} of ${self._settings.daily_usd:.2f}, so I can't "
                    "start this research. The limit resets at midnight UTC."
                )
            ],
            "answered_in_code": True,
            "jump_to": "end",
        }
