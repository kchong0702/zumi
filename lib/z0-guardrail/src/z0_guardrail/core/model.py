from typing import Protocol

from pydantic import BaseModel


class CheckerModel(Protocol):
    """The model a check asks, which the client brings"""

    async def answer(
        self, instructions: str, question: str, schema: type[BaseModel]
    ) -> object:
        """The model's answer to question under instructions, as an instance of schema
        or a dict of its fields; the check validates it, so the client needn't"""
        ...
