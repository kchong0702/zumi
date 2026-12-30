import asyncio
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from datetime import datetime, timedelta
from itertools import count
from uuid import UUID

import aiohttp
import structlog
from hindsight_client import Hindsight
from hindsight_client_api import LLMTracesApi
from hindsight_client_api.exceptions import ApiException, NotFoundException
from sqlalchemy.exc import SQLAlchemyError

from src.core.config import MemorySettings
from src.features.runs.schemas import MemoryCall

LISTED_AT_ONCE = 500
"""The most model calls Hindsight lists in one answer"""

LONGEST_CALL = timedelta(days=1)
"""Longer than any model call of Hindsight's takes, which it lists by its start"""


class HindsightMemory:
    def __init__(
        self,
        settings: MemorySettings,
        retain_mission: str,
        last_saved: Callable[[UUID], Awaitable[datetime | None]],
        save: Callable[[UUID, list[MemoryCall]], Awaitable[None]],
    ) -> None:
        """Keeps and recalls each user's memories in a Hindsight bank of their own at
        settings.url, extracting what retain_mission says to keep; save counts its
        model's calls for a user once each, the latest of which ended at last_saved"""
        self._settings = settings
        """Hindsight's API, the timeouts and how much to recall"""

        self._retain_mission = retain_mission
        """What Hindsight keeps of a user's message"""

        self._last_saved = last_saved
        """When the latest counted call for a user ended"""

        self._save = save
        """Counts the calls for a user that aren't counted yet"""

        self._retaining: set[asyncio.Task[None]] = set()
        """The retains still going on"""

        self._counting: dict[UUID, asyncio.Task[None]] = {}
        """The count still going on for each user"""

    async def recall(self, user_id: UUID, query: str) -> list[str]:
        """The user's memories that match query, none for a user Hindsight has no bank
        for; logs a failure, or no answer within the timeout, and recalls none"""
        try:
            async with (
                asyncio.timeout(self._settings.timeout_s),
                aclosing(
                    Hindsight(self._settings.url, timeout=self._settings.timeout_s)
                ) as client,
            ):
                response = await client.arecall(
                    str(user_id),
                    query,
                    budget=self._settings.recall_budget,
                    max_tokens=self._settings.recall_max_tokens,
                )
        except NotFoundException:
            return []
        except (ApiException, aiohttp.ClientError, TimeoutError):
            structlog.stdlib.get_logger().warning(
                "recalling the user's memories failed",
                user_id=str(user_id),
                exc_info=True,
            )
            return []
        return [result.text for result in response.results]

    async def _calls(self, traces: LLMTracesApi, user_id: UUID) -> list[MemoryCall]:
        """The calls Hindsight's model made for the user, but the older ones that are
        surely counted"""
        last = await self._last_saved(user_id)
        since = None if last is None else (last - LONGEST_CALL).isoformat()

        calls: dict[str, MemoryCall] = {}
        for offset in count(0, LISTED_AT_ONCE):
            page = await traces.list_llm_requests(
                str(user_id),
                call_type="llm",
                start_date=since,
                limit=LISTED_AT_ONCE,
                offset=offset,
            )
            for request in page.items:
                calls[request.id] = MemoryCall.model_validate(
                    request, from_attributes=True
                )
            if len(page.items) < LISTED_AT_ONCE:
                return list(calls.values())

    async def _count(self, user_id: UUID) -> None:
        """Counts what Hindsight's model did for the user until Hindsight has finished
        working on what it kept; a failure is logged and left to the next count"""
        try:
            async with aclosing(
                Hindsight(self._settings.url, timeout=self._settings.timeout_s)
            ) as client:
                traces = LLMTracesApi(client.banks.api_client)
                working = True
                while working:
                    latest = await client.operations.list_operations(
                        str(user_id), type="consolidation", limit=1
                    )
                    working = any(
                        operation.status in ("pending", "processing")
                        for operation in latest.operations
                    )
                    await asyncio.sleep(self._settings.count_every_s)
                    await self._save(user_id, await self._calls(traces, user_id))
        except (ApiException, aiohttp.ClientError, TimeoutError, SQLAlchemyError):
            structlog.stdlib.get_logger().warning(
                "counting what the user's memories cost failed",
                user_id=str(user_id),
                exc_info=True,
            )
        finally:
            if self._counting.get(user_id) is asyncio.current_task():
                del self._counting[user_id]

    async def _retain(
        self, user_id: UUID, run_id: UUID, message_id: str, text: str
    ) -> None:
        """Has Hindsight keep what text says about the user in their bank, made when
        missing, logs a failure or timeout, and starts counting what it costs"""
        log = structlog.stdlib.get_logger().bind(
            user_id=str(user_id), run_id=str(run_id)
        )
        timeout_s = self._settings.retain_timeout_s
        try:
            async with (
                asyncio.timeout(timeout_s),
                aclosing(Hindsight(self._settings.url, timeout=timeout_s)) as client,
            ):
                try:
                    await client.banks.get_bank_config(str(user_id))
                except NotFoundException:
                    await client.acreate_bank(
                        str(user_id), retain_mission=self._retain_mission
                    )
                await client.aretain(str(user_id), text, document_id=message_id)
        except (ApiException, aiohttp.ClientError, TimeoutError):
            log.warning("retaining the user's message failed", exc_info=True)

        earlier = self._counting.get(user_id)
        if earlier is not None:
            earlier.cancel()
        self._counting[user_id] = asyncio.create_task(self._count(user_id))

    async def retain(
        self, user_id: UUID, run_id: UUID, message_id: str, text: str
    ) -> None:
        """Starts keeping what the user said about themselves in text and goes on
        without waiting for it; retaining message_id again replaces what it kept"""
        retaining = asyncio.create_task(self._retain(user_id, run_id, message_id, text))
        self._retaining.add(retaining)
        retaining.add_done_callback(self._retaining.discard)

    async def finish(self) -> None:
        """Waits for the retains still going on, at most the timeout of a recall, and
        stops the counts, which the user's next retain catches up"""
        if self._retaining:
            await asyncio.wait(self._retaining, timeout=self._settings.timeout_s)

        for counting in self._counting.values():
            counting.cancel()


def hindsight_memory(
    settings: MemorySettings,
    retain_mission: str,
    last_saved: Callable[[UUID], Awaitable[datetime | None]],
    save: Callable[[UUID, list[MemoryCall]], Awaitable[None]],
) -> HindsightMemory | None:
    """Hindsight's memory, or None when no Hindsight is set"""
    if settings.url is None:
        return None
    return HindsightMemory(settings, retain_mission, last_saved, save)
