from contextlib import aclosing, suppress
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID, uuid4

import httpx
from hindsight_client import Hindsight
from hindsight_client_api.exceptions import NotFoundException
from hindsight_client_api.models.update_memory_request import UpdateMemoryRequest

from src.agents.memory import MemoryStore
from src.clients.hindsight import HindsightMemory


class EvalStore(MemoryStore, Protocol):
    async def forget(self, user_id: UUID, text: str) -> None:
        """Takes every memory of the user's that contains text out of recall"""
        ...

    async def drop(self, user_id: UUID) -> None:
        """Deletes everything the store holds for the user"""
        ...


async def hindsight_extraction(url: str) -> str:
    """How the Hindsight at url extracts what a retain keeps, as a new bank's
    retain_extraction_mode says"""
    bank = f"memory-eval-{uuid4()}"
    async with aclosing(Hindsight(url)) as client:
        await client.acreate_bank(bank)
        try:
            config = await client.aget_bank_config(bank)
        finally:
            await client.adelete_bank(bank)
    return config["config"]["retain_extraction_mode"]


@dataclass(frozen=True)
class HindsightEvalStore:
    memory: HindsightMemory
    url: str

    async def recall(self, user_id: UUID, query: str) -> list[str]:
        """The user's memories that match query, as the harness recalls them"""
        return await self.memory.recall(user_id, query)

    async def retain(self, user_id: UUID, message_id: str, text: str) -> None:
        """Keeps what the user said, as the harness retains it"""
        await self.memory.retain(user_id, message_id, text)

    async def forget(self, user_id: UUID, text: str) -> None:
        """Invalidates each of the user's facts that contains text, as the user's
        edits through the Zumi API will"""
        async with aclosing(Hindsight(self.url)) as client:
            listed = await client.alist_memories(str(user_id), state="valid")
            for item in listed.items:
                if item.fact_type != "observation" and text in item.text:
                    await client.memory.update_memory(
                        str(user_id),
                        item.id,
                        UpdateMemoryRequest(state="invalidated", reason="forgotten"),
                    )

    async def drop(self, user_id: UUID) -> None:
        """Deletes the user's bank"""
        async with aclosing(Hindsight(self.url)) as client:
            with suppress(NotFoundException):
                await client.adelete_bank(str(user_id))


@dataclass(frozen=True)
class MemosEvalStore:
    url: str
    timeout_s: float
    top_k: int

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """MemOS's answer to a POST of body to path"""
        async with httpx.AsyncClient(
            base_url=self.url, timeout=self.timeout_s
        ) as client:
            response = await client.post(path, json=body)
        response.raise_for_status()
        return response.json()

    async def _memories(self, user_id: UUID, query: str) -> list[tuple[str, str]]:
        """The id and text of each of the user's memories MemOS finds for query"""
        found = await self._post(
            "/product/search",
            {
                "query": query,
                "user_id": str(user_id),
                "readable_cube_ids": [str(user_id)],
                "top_k": self.top_k,
            },
        )
        return [
            (memory["id"], memory["memory"])
            for cube in found["data"]["text_mem"]
            for memory in cube["memories"]
        ]

    async def recall(self, user_id: UUID, query: str) -> list[str]:
        """The user's memories that match query"""
        return [text for _, text in await self._memories(user_id, query)]

    async def retain(self, user_id: UUID, message_id: str, text: str) -> None:
        """Keeps what the user said in the user's cube, waiting for MemOS to extract
        it; MemOS has no document id, so retaining a message again adds to it"""
        await self._post(
            "/product/add",
            {
                "user_id": str(user_id),
                "writable_cube_ids": [str(user_id)],
                "messages": [{"role": "user", "content": text}],
                "async_mode": "sync",
            },
        )

    async def forget(self, user_id: UUID, text: str) -> None:
        """Deletes each of the user's memories MemOS finds for text that contains it"""
        await self._post(
            "/product/delete_memory",
            {
                "writable_cube_ids": [str(user_id)],
                "memory_ids": [
                    id
                    for id, memory in await self._memories(user_id, text)
                    if text in memory
                ],
            },
        )

    async def drop(self, user_id: UUID) -> None:
        """Deletes every memory of the user's"""
        await self._post("/product/delete_memory", {"user_id": str(user_id)})
