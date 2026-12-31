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

_PICTURE = re.compile(r"!\[[^\]\n]*\]\(asset:([0-9a-f]{64})\)")
"""A picture the user attached, as its link in a message, holding its SHA-256"""


class AssetImageMiddleware(AgentMiddleware):
    def __init__(self, read_upload: ReadUpload, settings: PicturesSettings) -> None:
        """Shows the model the pictures the user's messages attach, fetched once a run
        with read_upload"""
        super().__init__()
        self._read_upload = read_upload
        self._settings = settings
        self._shown: dict[str, dict[str, str]] = {}

    async def _picture(self, sha256: str) -> dict[str, str]:
        """The picture with sha256 as an image block, or a text block saying why it
        can't be shown"""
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
        """Puts the newest pictures, at most max_shown, after the text of the messages
        that attach them, for this call only"""
        left = self._settings.max_shown
        messages = list(request.messages)
        for index in reversed(range(len(messages))):
            message = messages[index]
            if not isinstance(message, HumanMessage):
                continue
            attached = _PICTURE.findall(message.text)[:left]
            if not attached:
                continue
            left -= len(attached)
            messages[index] = message.model_copy(
                update={
                    "content": [
                        {"type": "text", "text": message.text},
                        *[await self._picture(sha256) for sha256 in attached],
                    ]
                }
            )
        return await handler(request.override(messages=messages))
