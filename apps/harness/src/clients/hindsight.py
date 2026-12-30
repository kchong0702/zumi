import asyncio
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from uuid import UUID

import aiohttp
import structlog
from hindsight_client import Hindsight
from hindsight_client_api.exceptions import ApiException, NotFoundException
from langchain_core.messages.ai import UsageMetadata

from src.core.config import MemorySettings


class HindsightMemory:
    def __init__(
        self,
        settings: MemorySettings,
        retain_mission: str,
        save: Callable[[UUID, str, UsageMetadata], Awaitable[None]],
    ) -> None:
        """Keeps and recalls each user's memories in a Hindsight bank of their own at
        settings.url, extracting what retain_mission says to keep; save counts the
        tokens a retain used under its user's run"""
        self._settings = settings
        """Hindsight's API, the timeouts and how much to recall"""

        self._retain_mission = retain_mission
        """What Hindsight keeps of a user's message"""

        self._save = save
        """Counts what a retain used"""

        self._retaining: set[asyncio.Task[None]] = set()
        """The retains still going on"""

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

    async def _retain(
        self, user_id: UUID, run_id: str, message_id: str, text: str
    ) -> None:
        """Has Hindsight keep what text says about the user in their bank, made with the
        retain mission when Hindsight has none, and saves the tokens it used under
        run_id; a failure, or no answer within the timeout, is logged"""
        log = structlog.stdlib.get_logger().bind(user_id=str(user_id), run_id=run_id)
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
                response = await client.aretain(
                    str(user_id), text, document_id=message_id
                )
        except (ApiException, aiohttp.ClientError, TimeoutError):
            log.warning("retaining the user's message failed", exc_info=True)
            return

        used = response.usage
        if used is None:
            log.warning("Hindsight didn't report what a retain used")
            return
        read = used.input_tokens or 0
        thought = used.thoughts_tokens or 0
        written = (used.output_tokens or 0) + thought
        await self._save(
            user_id,
            run_id,
            UsageMetadata(
                input_tokens=read,
                output_tokens=written,
                total_tokens=read + written,
                input_token_details={"cache_read": used.cached_tokens or 0},
                output_token_details={"reasoning": thought},
            ),
        )

    async def retain(
        self, user_id: UUID, run_id: str, message_id: str, text: str
    ) -> None:
        """Starts keeping what the user said about themselves in text and goes on
        without waiting for it; retaining message_id again replaces what it kept"""
        retaining = asyncio.create_task(self._retain(user_id, run_id, message_id, text))
        self._retaining.add(retaining)
        retaining.add_done_callback(self._retaining.discard)

    async def finish(self) -> None:
        """Waits for the retains still going on, at most the timeout of a recall"""
        if self._retaining:
            await asyncio.wait(self._retaining, timeout=self._settings.timeout_s)


def hindsight_memory(
    settings: MemorySettings,
    retain_mission: str,
    save: Callable[[UUID, str, UsageMetadata], Awaitable[None]],
) -> HindsightMemory | None:
    """Hindsight's memory, or None when no Hindsight is set"""
    if settings.url is None:
        return None
    return HindsightMemory(settings, retain_mission, save)
