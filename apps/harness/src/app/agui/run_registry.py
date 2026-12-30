from typing import Protocol
from uuid import UUID

from src.clients.zumi_api import RunTokenAuth


class RunRegistry(Protocol):
    async def register_run(self, run_id: UUID, access_token: str) -> bool:
        """Registers the run as the caller with access_token and says whether it did"""

    async def end_run(self, run_id: UUID) -> None:
        """Ends the registered run"""

    def run_tokens(self, run_id: UUID, user_id: UUID, registered: bool) -> RunTokenAuth:
        """The tokens user_id's run acts with; an unregistered run gets none"""
