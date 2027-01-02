import base64
import re
from collections.abc import Awaitable, Callable
from typing import override

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import HumanMessage

from src.clients.errors import UploadUnreadable
from src.core.config import PicturesSettings
from src.infrastructure.sources import ReadUpload


class AssetImageMiddleware(AgentMiddleware):
    def __init__(
        self, read_upload: ReadUpload | None, settings: PicturesSettings
    ) -> None:
        """Shows the model the pictures the user's messages attach, fetched once a run
        with read_upload, none without one"""
        super().__init__()
        self._read_upload = read_upload
        self._settings = settings
        self._shown: dict[str, dict[str, str]] = {}

    async def _picture(self, sha256: str) -> dict[str, str]:
        """The picture with sha256 as an image block, or a text block saying why it
        can't be shown"""
        if self._read_upload is None:
            return {
                "type": "text",
                "text": "This picture can't be shown: there is no Zumi API to read it from",
            }
        if sha256 not in self._shown:
            try:
                media_type, content = await self._read_upload(
                    sha256, self._settings.max_bytes
                )
            except UploadUnreadable as error:
                self._shown[sha256] = {
                    "type": "text",
                    "text": f"This picture can't be shown: {error}",
                }
            else:
                self._shown[sha256] = (
                    {
                        "type": "image",
                        "base64": base64.b64encode(content).decode(),
                        "mime_type": media_type,
                    }
                    if media_type.startswith("image/")
                    else {"type": "text", "text": f"asset:{sha256} isn't a picture"}
                )
        return self._shown[sha256]

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Loads the newest attached pictures, at most max_shown, in place of their
        image blocks, and leaves out the older ones, for this call only"""
        left = self._settings.max_shown
        messages = list(request.messages)
        for index in reversed(range(len(messages))):
            message = messages[index]
            if not isinstance(message, HumanMessage) or isinstance(
                message.content, str
            ):
                continue
            content: list[str | dict] = []
            for block in message.content:
                if not (
                    isinstance(block, dict)
                    and block.get("type") == "image"
                    and re.fullmatch("[0-9a-f]{64}", block.get("file_id") or "")
                ):
                    content.append(block)
                elif left:
                    left -= 1
                    content.append(await self._picture(block["file_id"]))
            messages[index] = message.model_copy(update={"content": content})
        return await handler(request.override(messages=messages))
