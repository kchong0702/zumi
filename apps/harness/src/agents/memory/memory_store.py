from functools import cache
from pathlib import Path
from typing import Protocol
from uuid import UUID

from src.agents.prompt import read_prompt


class MemoryStore(Protocol):
    async def recall(self, user_id: UUID, query: str) -> list[str]:
        """The user's memories that match query, none when the store fails"""
        ...

    async def retain(
        self, user_id: UUID, run_id: UUID, message_id: str, text: str
    ) -> None:
        """Keeps what the user said about themselves in text, which costs their run
        run_id; retaining message_id again replaces what it kept"""
        ...


@cache
def retain_mission() -> str:
    """What a memory store keeps of what the user said"""
    return read_prompt(Path(__file__).with_suffix(".md"))
