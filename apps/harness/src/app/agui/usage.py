import asyncio
import time
from collections import Counter
from collections.abc import Mapping
from itertools import chain
from typing import NamedTuple, override
from uuid import UUID

import anthropic
import httpx
import httpx2
import openai
import structlog
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    ToolMessage,
)
from langchain_core.messages.ai import UsageMetadata, add_ai_message_chunks
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.outputs import (
    ChatGeneration,
    ChatGenerationChunk,
    GenerationChunk,
    LLMResult,
)
from langgraph.errors import GraphRecursionError, is_invalid_resume
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.errors import PlansRefused
from src.core.config import SpendSettings
from src.features.runs.enums import RunErrorCode
from src.features.runs.pricing import tool_cost
from src.features.runs.repository import create_usage
from src.features.runs.schemas import ModelUsage, ToolUsage
from src.features.runs.usage import model_usage, save_usage


def _label(metadata: Mapping[str, object] | None, key: str) -> str | None:
    """A callback's run metadata label, such as ls_model_name, when it is set"""
    value = (metadata or {}).get(key)
    return value if isinstance(value, str) else None


class _Tried(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    provider: str | None = None
    """The service asked, none for a tool of the harness's own"""

    failed: bool
    """Whether it gave no answer"""

    results: int = 0
    """The results it returned, or was sent to rank"""


class _Answered(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    provider: str | None = None
    """The service that answered"""

    tried: list[_Tried] = []
    """Every service the call asked, when the tool lists them"""


def _tried(message: ToolMessage) -> list[_Tried]:
    """The services a tool call asked, which an MCP tool's artifact names in its
    structured content"""
    artifact = message.artifact
    content = artifact.get("structured_content") if isinstance(artifact, dict) else None
    answered = _Answered.model_validate(content or {})
    return answered.tried or [
        _Tried(provider=answered.provider, failed=message.status == "error")
    ]


class _ModelCall(NamedTuple):
    agent: str
    """The agent that made the call"""

    model: str | None
    """The model, when its chat model names it"""

    messages: list[BaseMessage]
    """What the model was sent"""

    tools: list[dict[str, object]]
    """The tools the model was offered"""

    received: list[AIMessageChunk]
    """What the model streamed so far"""


def _joined(chunks: list[AIMessageChunk]) -> AIMessageChunk | None:
    """The message chunks make up, none without any"""
    return add_ai_message_chunks(chunks[0], *chunks[1:]) if chunks else None


def _estimated(call: _ModelCall, answer: AIMessage | None) -> UsageMetadata:
    """The tokens of a call whose provider didn't report them all: the input it
    reported, else about what call sent, and about what answer holds as output, never
    less than it reported"""
    written = 0 if answer is None else count_tokens_approximately([answer])
    reported = None if answer is None else answer.usage_metadata
    if reported is None:
        read = count_tokens_approximately(call.messages, tools=call.tools)
        return UsageMetadata(
            input_tokens=read, output_tokens=written, total_tokens=read + written
        )
    written = max(written, reported["output_tokens"])
    return {
        **reported,
        "output_tokens": written,
        "total_tokens": reported["input_tokens"] + written,
    }


def _unreached(error: BaseException | None) -> bool:
    """Whether error comes from a connection that was never made"""
    return error is not None and (
        isinstance(error, httpx2.ConnectError | httpx2.ConnectTimeout)
        or _unreached(error.__cause__)
    )


class RunUsage(AsyncCallbackHandler):
    def __init__(
        self,
        agent: str,
        provider: str,
        spend: SpendSettings,
        sessions: async_sessionmaker[AsyncSession],
        user_id: UUID,
        run_id: UUID,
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
        self.error: BaseException | None = None
        """The error that ended the run's graph, if one did"""
        self._models: dict[UUID, _ModelCall] = {}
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

    async def _count_model(self, call: _ModelCall, usage: UsageMetadata) -> None:
        """Counts a model call that used usage"""
        await self._count(
            model_usage(self._spend, call.agent, self.provider, call.model, usage)
        )

    async def _count_estimated(
        self, call: _ModelCall, answer: AIMessage | None
    ) -> None:
        """Counts a model call whose provider didn't report all its tokens, estimated
        from what call sent and answer holds, and logs it"""
        usage = _estimated(call, answer)
        structlog.stdlib.get_logger().warning(
            "a model call's cost is an estimate",
            run_id=str(self._run_id),
            model=call.model,
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
        )
        await self._count_model(call, usage)

    async def saved(self) -> None:
        """Counts the model calls the run stopped, waits until every call is saved and
        saves once more each one that failed"""
        for run_id in list(self._models):
            call = self._models.pop(run_id)
            await self._count_estimated(call, _joined(call.received))
        await asyncio.gather(*self._saves, return_exceptions=True)

        unsaved, self._unsaved = self._unsaved, []
        for usage in unsaved:
            await save_usage(self._sessions, self._user_id, self._run_id, usage)

    async def _count_tool(self, run_id: UUID, tried: list[_Tried]) -> None:
        """Counts the tool call that ended once for each service it asked, its time on
        the first"""
        agent, tool, started = self._tools.pop(run_id)
        duration_ms = round((time.monotonic() - started) * 1000)
        for number, service in enumerate(tried):
            await self._count(
                ToolUsage(
                    agent=agent,
                    tool=tool,
                    provider=service.provider,
                    failed=service.failed,
                    duration_ms=0 if number else duration_ms,
                    cost=tool_cost(self._spend, service.provider, service.results),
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
        """Notes which agent and model the call is for, and what it sends"""
        params = kwargs.get("invocation_params")
        tools = params.get("tools") if isinstance(params, Mapping) else None
        self._models[run_id] = _ModelCall(
            agent=_label(metadata, "lc_agent_name") or self.agent,
            model=_label(metadata, "ls_model_name"),
            messages=messages[0],
            tools=tools if isinstance(tools, list) else [],
            received=[],
        )

    @override
    async def on_llm_new_token(
        self,
        token: str,
        *,
        chunk: GenerationChunk | ChatGenerationChunk | None = None,
        run_id: UUID,
        **kwargs: object,
    ) -> None:
        """Keeps what the model streams, for the estimate of a call that is stopped"""
        call = self._models.get(run_id)
        if (
            call is not None
            and isinstance(chunk, ChatGenerationChunk)
            and isinstance(chunk.message, AIMessageChunk)
        ):
            call.received.append(chunk.message)

    @override
    async def on_llm_end(
        self, response: LLMResult, *, run_id: UUID, **kwargs: object
    ) -> None:
        """Counts the tokens the model reported for the call, else an estimate"""
        call = self._models.pop(run_id)
        for generation in chain.from_iterable(response.generations):
            if isinstance(generation, ChatGeneration) and isinstance(
                generation.message, AIMessage
            ):
                if generation.message.usage_metadata is None:
                    await self._count_estimated(call, generation.message)
                else:
                    await self._count_model(call, generation.message.usage_metadata)

    @override
    async def on_llm_error(
        self, error: BaseException, *, run_id: UUID, **kwargs: object
    ) -> None:
        """Counts an estimate of the call that failed or was stopped, unless it never
        reached its provider or was refused before any answer, which costs nothing"""
        call = self._models.pop(run_id, None)
        if call is None or (
            not call.received
            and (
                isinstance(error, (anthropic.APIStatusError, openai.APIStatusError))
                or _unreached(error)
            )
        ):
            return
        await self._count_estimated(call, _joined(call.received))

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
        """Counts the call, as failed when it returned an error to the model, with the
        services an MCP tool asked as its providers"""
        await self._count_tool(
            run_id,
            _tried(output)
            if isinstance(output, ToolMessage)
            else [_Tried(failed=False)],
        )

    @override
    async def on_tool_error(
        self, error: BaseException, *, run_id: UUID, **kwargs: object
    ) -> None:
        """Counts the call as failed and remembers its error"""
        self._tool_errors.append(error)
        await self._count_tool(run_id, [_Tried(failed=True)])

    @override
    async def on_chain_error(
        self, error: BaseException, *, run_id: UUID, **kwargs: object
    ) -> None:
        """Keeps the error, which ends as the one the whole run failed with"""
        self.error = error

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
        error = self.error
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
            return RunErrorCode.call_timeout
        if any(error is tool_error for tool_error in self._tool_errors):
            return RunErrorCode.tool_error
        return RunErrorCode.model_error
