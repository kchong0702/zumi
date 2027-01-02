from collections.abc import Mapping
from typing import Any

from langchain_core.messages import (
    HumanMessage,
    add_notification_metadata,
    get_notification_metadata,
)

REPAIR = "repair"
"""The notification source of a message that sends Sothoth back to fix its work"""


def repairing(state: Mapping[str, Any]) -> bool:
    """Whether the research call goes on after being sent back to fix its work"""
    return (get_notification_metadata(state["messages"][-1]) or {}).get(
        "source"
    ) == REPAIR


def sent_back(text: str) -> HumanMessage:
    """The message that sends the model back to fix its work with text"""
    return add_notification_metadata(HumanMessage(text), source=REPAIR)
