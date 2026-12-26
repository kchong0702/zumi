import re
from typing import Any

PRIVATE = "untrusted private"
"""How the tag around an answer from a user's connected account marks it"""

_ANSWER = re.compile(rf"<([^\s<>]+) {PRIVATE}>.*?(?:</\1>|\Z)", re.DOTALL)


def without_private_answers(value: Any) -> Any:
    """value with the text inside every tag marked PRIVATE, however deep, left out"""
    if isinstance(value, str):
        return _ANSWER.sub(rf"<\1 {PRIVATE}>[left out]</\1>", value)
    if isinstance(value, dict):
        return {key: without_private_answers(held) for key, held in value.items()}
    if isinstance(value, list | tuple):
        return [without_private_answers(held) for held in value]
    return value
