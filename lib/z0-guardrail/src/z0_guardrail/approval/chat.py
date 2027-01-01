import re
from collections.abc import Collection, Sequence

from pydantic import JsonValue

from z0_guardrail.approval.schemas import (
    AgentMessage,
    ChatEntry,
    PastAction,
    Policy,
    UserMessage,
)
from z0_guardrail.approval.settings import ApprovalCheckSettings

_ADDRESS = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+")
"""An email address inside a text"""

_TYPED = re.compile(_ADDRESS.pattern, re.ASCII)
"""An address the user typed right after other letters, such as Chinese ones"""

_NAMED = re.compile(rf'([^"<>:,;\n]{{1,80}})"?\s*<({_ADDRESS.pattern})>')
"""An address with the name written before it"""


def _is_from_user(message: UserMessage, policy: Policy) -> bool:
    """Whether message is the user's own, typed or as policy counts it"""
    return message.through is None or message.through in policy.asks_for_user


def _user_entry(
    message: UserMessage, settings: ApprovalCheckSettings
) -> dict[str, JsonValue]:
    """The user's message as the checker reads it"""
    text = message.text
    if len(text) > settings.max_text_chars:
        half = settings.max_text_chars // 2
        text = text[:half] + settings.cut + text[-half:]

    if message.through is not None:
        return {"from": "user", "through": message.through, "text": text}
    return {"from": "user", "text": text}


def chat_history(
    chat: Sequence[ChatEntry],
    guarded: Collection[str],
    policy: Policy,
    settings: ApprovalCheckSettings,
) -> list[dict[str, JsonValue]]:
    """What the checker reads of chat: what the user wrote, the reply each message
    answered, and the guarded actions taken so far"""
    entries: list[dict[str, JsonValue]] = []
    reply = ""

    for entry in chat:
        if isinstance(entry, AgentMessage):
            reply = entry.text
        elif isinstance(entry, PastAction):
            if entry.name in guarded:
                entries.append(
                    {
                        "action": entry.name,
                        "arguments": entry.args,
                        "outcome": entry.outcome,
                    }
                )
        elif _is_from_user(entry, policy):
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
            entries.append(_user_entry(entry, settings))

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
    args: JsonValue, chat: Sequence[ChatEntry], policy: Policy
) -> dict[str, str]:
    """Where each address in args was first seen: in the user's message, in a tool's
    answer and beside which name, or nowhere"""
    typed = {
        address.lstrip("'`")
        for entry in chat
        if isinstance(entry, UserMessage) and _is_from_user(entry, policy)
        for pattern in (_ADDRESS, _TYPED)
        for address in _addresses(entry.text, pattern)
    }
    answers: dict[str, str] = {}
    names: dict[str, str] = {}
    owners: dict[str, set[str]] = {}
    for entry in chat:
        if isinstance(entry, PastAction):
            for address in _addresses(entry.answer):
                answers.setdefault(address, entry.name)
            for found, address in _NAMED.findall(entry.answer):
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
