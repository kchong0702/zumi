import re
from collections.abc import Sequence

from langchain_core.messages import AnyMessage, ToolMessage
from pydantic import JsonValue

from x0_guardrail.history import is_from_user
from x0_guardrail.policy import Policy

_ADDRESS = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+")
"""An email address inside a text"""

_TYPED = re.compile(_ADDRESS.pattern, re.ASCII)
"""An address the user typed right after other letters, such as Chinese ones"""

_NAMED = re.compile(rf'([^"<>:,;\n]{{1,80}})"?\s*<({_ADDRESS.pattern})>')
"""An address with the name written before it"""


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
