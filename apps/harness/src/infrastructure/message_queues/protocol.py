from typing import Protocol

from src.shared.outbox.schemas import OutboxMessageRead


class MessageQueue(Protocol):
    @property
    def connected(self) -> bool:
        """Whether messages can be sent now"""

    async def connect(self, name: str) -> None:
        """Connects this process as name, trying again until it works, unless no queue
        is set"""

    async def send(self, message: OutboxMessageRead) -> bool:
        """Sends the message to the services that read its subject and says whether the
        queue has it or no longer needs it; one sent twice reaches them once"""

    async def close(self) -> None:
        """Closes the connection, if any"""
