import asyncio
from contextlib import aclosing
from uuid import UUID

import aiohttp
import structlog
from hindsight_client import Hindsight
from hindsight_client_api.exceptions import ApiException, NotFoundException

from src.core.config import MemorySettings


class HindsightMemory:
    def __init__(self, url: str, settings: MemorySettings, retain_mission: str) -> None:
        """Keeps and recalls each user's memories in a Hindsight bank of their own at url,
        extracting what retain_mission says to keep"""
        self._url = url
        """Hindsight's API"""

        self._settings = settings
        """The timeout, how much to recall and whether retains wait on extraction"""

        self._retain_mission = retain_mission
        """What Hindsight keeps of a user's message"""

        self._banks: set[UUID] = set()
        """Users whose bank this process has seen in Hindsight"""

    async def recall(self, user_id: UUID, query: str) -> list[str]:
        """The user's memories that match query, none for a user Hindsight has no bank
        for; logs a failure, or no answer within the timeout, and recalls none"""
        try:
            async with (
                asyncio.timeout(self._settings.timeout_s),
                aclosing(
                    Hindsight(self._url, timeout=self._settings.timeout_s)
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

    async def retain(self, user_id: UUID, message_id: str, text: str) -> None:
        """Hands Hindsight what the user said to keep what it says about them, in their
        bank, made with the retain mission when Hindsight has none; retaining message_id
        again replaces what it kept, and a failure, or no answer within the timeout, is
        logged"""
        try:
            async with (
                asyncio.timeout(self._settings.timeout_s),
                aclosing(
                    Hindsight(self._url, timeout=self._settings.timeout_s)
                ) as client,
            ):
                if user_id not in self._banks:
                    try:
                        await client.banks.get_bank_config(str(user_id))
                    except NotFoundException:
                        await client.acreate_bank(
                            str(user_id), retain_mission=self._retain_mission
                        )
                    self._banks.add(user_id)
                await client.aretain(
                    str(user_id),
                    text,
                    document_id=message_id,
                    retain_async=self._settings.retain_async,
                )
        except (ApiException, aiohttp.ClientError, TimeoutError):
            structlog.stdlib.get_logger().warning(
                "retaining the user's message failed",
                user_id=str(user_id),
                exc_info=True,
            )


def hindsight_memory(
    settings: MemorySettings, retain_mission: str
) -> HindsightMemory | None:
    """Hindsight's memory, or None when no Hindsight is set"""
    if settings.url is None:
        return None
    return HindsightMemory(settings.url, settings, retain_mission)
