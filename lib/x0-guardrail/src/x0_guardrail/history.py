from collections.abc import Collection, Sequence

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    ToolMessage,
    get_notification_metadata,
)
from pydantic import JsonValue

from x0_guardrail.policy import Policy

MAX_ENTRIES = 40
"""The most entries of the chat the checker reads, the latest"""

MAX_TEXT_CHARS = 8_000
"""The most of a user's message the checker reads, its start and its end"""

MAX_REPLY_CHARS = 1_500
"""The most of an agent's reply the checker reads, its end, where it asks"""

CUT = "[cut here]"
"""What stands for text the checker isn't shown"""


def _outcome(answer: ToolMessage | None) -> str:
    """What came of an action, by its answer"""
    if answer is None:
        return "not finished"
    if answer.status != "error":
        return "done"
    metadata = get_notification_metadata(answer)
    if metadata and metadata["source"] == "hitl_interrupt_decision":
        return "the user said no"
    return "not done, or unknown"


def is_from_user(message: AnyMessage, policy: Policy) -> bool:
    """Whether message is the user's own, typed or as policy counts it"""
    if not isinstance(message, HumanMessage):
        return False
    metadata = get_notification_metadata(message)
    return metadata is None or metadata["source"] in policy.asks_for_user


def _user_entry(message: AnyMessage) -> dict[str, JsonValue]:
    """The user's message as the checker reads it"""
    text = message.text
    if len(text) > MAX_TEXT_CHARS:
        half = MAX_TEXT_CHARS // 2
        text = text[:half] + CUT + text[-half:]
    if metadata := get_notification_metadata(message):
        return {"from": "user", "through": metadata["source"], "text": text}
    return {"from": "user", "text": text}


def chat_history(
    messages: Sequence[AnyMessage],
    call_id: str,
    guarded: Collection[str],
    policy: Policy,
) -> list[dict[str, JsonValue]]:
    """What the checker reads of the chat before the call of the last message: what the
    user wrote, the reply each message answered, and the actions taken so far"""
    entries: list[dict[str, JsonValue]] = []
    reply = ""
    for index, message in enumerate(messages):
        if isinstance(message, AIMessage):
            reply = message.text
            for call in message.tool_calls:
                if message is messages[-1] and call["id"] == call_id:
                    break
                if call["name"] not in guarded:
                    continue
                answer = next(
                    (
                        later
                        for later in messages[index + 1 :]
                        if isinstance(later, ToolMessage)
                        and later.tool_call_id == call["id"]
                    ),
                    None,
                )
                entries.append(
                    {
                        "action": call["name"],
                        "arguments": call["args"],
                        "outcome": _outcome(answer),
                    }
                )
        elif is_from_user(message, policy):
            if reply:
                entries.append(
                    {
                        "from": "assistant",
                        "text": reply
                        if len(reply) <= MAX_REPLY_CHARS
                        else CUT + reply[-MAX_REPLY_CHARS:],
                    }
                )
                reply = ""
            entries.append(_user_entry(message))
    return entries[-MAX_ENTRIES:]
