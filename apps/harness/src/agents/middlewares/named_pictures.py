from collections.abc import Sequence

from langchain_core.messages import AnyMessage, HumanMessage


def named_pictures(messages: Sequence[AnyMessage], text: str) -> list[dict]:
    """The image blocks of the pictures in the user's messages that text names as
    asset:<sha256>, once each"""
    return list(
        {
            block["file_id"]: block
            for message in messages
            if isinstance(message, HumanMessage)
            and not isinstance(message.content, str)
            for block in message.content
            if isinstance(block, dict)
            and block.get("type") == "image"
            and f"asset:{block.get('file_id')}" in text
        }.values()
    )
