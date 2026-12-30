import asyncio
import time
from collections import Counter
from collections.abc import Mapping
from decimal import Decimal
from itertools import chain
from typing import override
from uuid import UUID

import httpx
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langgraph.errors import GraphRecursionError, is_invalid_resume
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.errors import PlansRefused
from src.core.config import SpendSettings
from src.features.runs.enums import RunErrorCode
from src.features.runs.repository import create_usage
from src.features.runs.schemas import ModelUsage, ToolUsage
from src.features.runs.usage import model_usage, save_usage


def _label(metadata: Mapping[str, object] | None, key: str) -> str | None:
    """A callback's run metadata label, such as ls_model_name, when it is set"""
    value = (metadata or {}).get(key)
    return value if isinstance(value, str) else None


def _tool_provider(artifact: object) -> str | None:
    """The provider an MCP tool's artifact names in its structured content"""
    if not isinstance(artifact, Mapping):
        return None
    content = artifact.get("structured_content")
    provider = content.get("provider") if isinstance(content, Mapping) else None
    return provider if isinstance(provider, str) else None


class RunUsage(AsyncCallbackHandler):
    def __init__(
        self,
        agent: str,
        provider: str,
        spend: SpendSettings,
        sessions: async_sessionmaker[AsyncSession],
        user_id: UUID,
        run_id: str,
    ) -> None:
        """Saves each model and tool call of user_id's run run_id of agent, whose models
        run on provider, with its price in spend, totals them, and keeps the error that
        ended the run"""
        self.agent = agent
        self.provider = provider
        self._spend = spend
        self._sessions = sessions
        self._user_id = user_id
        self._run_id = run_id
        self._error: BaseException | None = None
        self._models: dict[UUID, tuple[str, str | None]] = {}
        self._tools: dict[UUID, tuple[str, str, float]] = {}
        self._tool_errors: list[BaseException] = []
        self._calls: list[ModelUsage | ToolUsage] = []
        self._saves: set[asyncio.Task[None]] = set()
        self._unsaved: list[ModelUsage | ToolUsage] = []

    async def _save(self, usage: ModelUsage | ToolUsage) -> None:
        """Saves a call, keeping one that fails for saved to try again"""
        try:
            await create_usage(self._sessions, self._user_id, self._run_id, usage)
        except SQLAlchemyError:
            self._unsaved.append(usage)

    async def _count(self, usage: ModelUsage | ToolUsage) -> None:
        """Counts a call and waits until it is saved, which goes on when the run is
        cancelled meanwhile"""
        self._calls.append(usage)
        save = asyncio.create_task(self._save(usage))
        self._saves.add(save)
        save.add_done_callback(self._saves.discard)
        await asyncio.shield(save)

    async def saved(self) -> None:
        """Waits until every call is saved and saves once more each one that failed"""
        await asyncio.gather(*self._saves, return_exceptions=True)

        unsaved, self._unsaved = self._unsaved, []
        for usage in unsaved:
            await save_usage(self._sessions, self._user_id, self._run_id, usage)

    async def _count_tool(
        self, run_id: UUID, provider: str | None, failed: bool
    ) -> None:
        """Counts the tool call that ended"""
        agent, tool, started = self._tools.pop(run_id)
        await self._count(
            ToolUsage(
                agent=agent,
                tool=tool,
                provider=provider,
                failed=failed,
                duration_ms=round((time.monotonic() - started) * 1000),
                cost=self._spend.tool_prices.get(provider or "", Decimal(0)),
                currency=self._spend.currency,
            )
        )

    @override
    async def on_chat_model_start(
        self,
        serialized: dict[str, object],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        metadata: dict[str, object] | None = None,
        **kwargs: object,
    ) -> None:
        """Notes which agent and model the call is for"""
        self._models[run_id] = (
            _label(metadata, "lc_agent_name") or self.agent,
            _label(metadata, "ls_model_name"),
        )

    @override
    async def on_llm_end(
        self, response: LLMResult, *, run_id: UUID, **kwargs: object
    ) -> None:
        """Counts the tokens the model reported for the call"""
        agent, model = self._models.pop(run_id)
        for generation in chain.from_iterable(response.generations):
            if (
                isinstance(generation, ChatGeneration)
                and isinstance(generation.message, AIMessage)
                and generation.message.usage_metadata is not None
            ):
                await self._count(
                    model_usage(
                        self._spend,
                        agent,
                        self.provider,
                        model,
                        generation.message.usage_metadata,
                    )
                )

    @override
    async def on_llm_error(
        self, error: BaseException, *, run_id: UUID, **kwargs: object
    ) -> None:
        """Forgets the failed call"""
        self._models.pop(run_id, None)

    @override
    async def on_tool_start(
        self,
        serialized: dict[str, object],
        input_str: str,
        *,
        run_id: UUID,
        metadata: dict[str, object] | None = None,
        **kwargs: object,
    ) -> None:
        """Notes which agent called which tool, and when"""
        self._tools[run_id] = (
            _label(metadata, "lc_agent_name") or self.agent,
            str(serialized["name"]),
            time.monotonic(),
        )

    @override
    async def on_tool_end(
        self, output: object, *, run_id: UUID, **kwargs: object
    ) -> None:
        """Counts the call, as failed when it returned an error to the model; an MCP
        tool's structured content names the service that answered as its provider"""
        message = output if isinstance(output, ToolMessage) else None
        await self._count_tool(
            run_id,
            _tool_provider(message.artifact) if message is not None else None,
            message is not None and message.status == "error",
        )

    @override
    async def on_tool_error(
        self, error: BaseException, *, run_id: UUID, **kwargs: object
    ) -> None:
        """Counts the call as failed and remembers its error"""
        self._tool_errors.append(error)
        await self._count_tool(run_id, None, True)

    @override
    async def on_chain_error(
        self, error: BaseException, *, run_id: UUID, **kwargs: object
    ) -> None:
        """Keeps the error, which ends as the one the whole run failed with"""
        self._error = error

    def agent_usage(self) -> list[dict[str, str | int | None]]:
        """The run's tokens by agent, provider and model, as the app reads them"""
        totals: dict[tuple[str, str, str | None], Counter[str]] = {}
        for call in self._calls:
            if isinstance(call, ModelUsage):
                totals.setdefault(
                    (call.agent, call.provider, call.model), Counter()
                ).update(
                    call.model_dump(
                        by_alias=True,
                        exclude={
                            "agent",
                            "provider",
                            "model",
                            "created_at",
                            "cost",
                            "currency",
                        },
                    )
                )
        return [
            {"agent": agent, "provider": provider, "model": model, **tokens}
            for (agent, provider, model), tokens in totals.items()
        ]

    def tool_usage(self) -> list[dict[str, str | int | None]]:
        """The run's tool calls by agent, tool and provider, as the app reads them"""
        totals: dict[tuple[str, str, str | None], Counter[str]] = {}
        for call in self._calls:
            if isinstance(call, ToolUsage):
                totals.setdefault(
                    (call.agent, call.tool, call.provider), Counter()
                ).update(
                    calls=1, failures=int(call.failed), durationMs=call.duration_ms
                )
        return [
            {"agent": agent, "tool": tool, "provider": provider, **calls}
            for (agent, tool, provider), calls in totals.items()
        ]

    def error_code(self) -> RunErrorCode:
        """Why the run failed, from the error that ended it"""
        error = self._error
        if isinstance(error, GraphRecursionError):
            return RunErrorCode.recursion_limit
        if isinstance(error, PlansRefused):
            return RunErrorCode.plan_refused
        if error is not None and is_invalid_resume(error):
            return RunErrorCode.invalid_resume
        if error is not None and any(
            isinstance(cause, TimeoutError | httpx.TimeoutException)
            for cause in (error, error.__cause__)
        ):
            return RunErrorCode.timeout
        if any(error is tool_error for tool_error in self._tool_errors):
            return RunErrorCode.tool_error
        return RunErrorCode.model_error
