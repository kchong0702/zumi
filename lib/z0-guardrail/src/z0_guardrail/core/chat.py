import re
from collections.abc import Collection, Sequence

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    ToolMessage,
    get_notification_metadata,
)
from pydantic import JsonValue

from z0_guardrail.config.settings import GuardrailSettings
from z0_guardrail.core.schemas import Policy

_ADDRESS = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+")
"""An email address inside a text"""

_TYPED = re.compile(_ADDRESS.pattern, re.ASCII)
"""An address the user typed right after other letters, such as Chinese ones"""

_NAMED = re.compile(rf'([^"<>:,;\n]{{1,80}})"?\s*<({_ADDRESS.pattern})>')
"""An address with the name written before it"""


def untrusted(tag: str, text: str, mark: str = "untrusted") -> str:
    """text inside <tag mark>, with any closing tag in it escaped"""
    escaped = re.sub(f"</({tag})", r"&lt;/\1", text, flags=re.IGNORECASE)
    return f"<{tag} {mark}>\n{escaped}\n</{tag}>"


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


def _user_entry(
    message: AnyMessage, settings: GuardrailSettings
) -> dict[str, JsonValue]:
    """The user's message as the checker reads it"""
    text = message.text
    if len(text) > settings.max_text_chars:
        half = settings.max_text_chars // 2
        text = text[:half] + settings.cut + text[-half:]
    if metadata := get_notification_metadata(message):
        return {"from": "user", "through": metadata["source"], "text": text}
    return {"from": "user", "text": text}


def chat_history(
    messages: Sequence[AnyMessage],
    call_id: str,
    guarded: Collection[str],
    policy: Policy,
    settings: GuardrailSettings,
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
                        if len(reply) <= settings.max_reply_chars
                        else settings.cut + reply[-settings.max_reply_chars :],
                    }
                )
                reply = ""
            entries.append(_user_entry(message, settings))
    return entries[-settings.max_entries :]


def _addresses(text: str, pattern: re.Pattern[str] = _ADDRESS) -> list[str]:
    """Each address pattern finds in text once, in lower case"""
    return list(dict.fromkeys(found.lower() for found in pattern.findall(text)))


def _texts(value: JsonValue) -> list[str]:
    """Every text in value, however deep"""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for held in value.values() for text in _texts(held)]
    if isinstance(value, list):
        return [text for held in value for text in _texts(held)]
    return []


def address_origins(
    args: JsonValue, messages: Sequence[AnyMessage], policy: Policy
) -> dict[str, str]:
    """Where each address in args was first seen: in the user's message, in a tool's
    answer and beside which name, or nowhere"""
    typed = {
        address.lstrip("'`")
        for message in messages
        if is_from_user(message, policy)
        for pattern in (_ADDRESS, _TYPED)
        for address in _addresses(message.text, pattern)
    }
    answers: dict[str, str] = {}
    names: dict[str, str] = {}
    owners: dict[str, set[str]] = {}
    for message in messages:
        if isinstance(message, ToolMessage):
            for address in _addresses(message.text):
                answers.setdefault(address, message.name or "a tool")
            for found, address in _NAMED.findall(message.text):
                name = found.strip(" \\")
                names.setdefault(address.lower(), name)
                owners.setdefault(name.lower(), set()).add(address.lower())

    def origin(address: str) -> str:
        """Where the address was first seen"""
        if address in typed:
            return "in a message of the user"
        if address not in answers:
            return "in no message of the user and no answer"
        where = f"found in the answer of {answers[address]}"
        if not (name := names.get(address)):
            return f"{where}, with no name beside it"
        if len(owners[name.lower()]) > 1:
            return f"{where}, as {name}, a name that other addresses have too"
        return f"{where}, as {name}"

    return {address: origin(address) for address in _addresses("\n".join(_texts(args)))}
