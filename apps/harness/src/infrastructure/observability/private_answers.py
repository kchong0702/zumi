import re
from typing import Any

from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.trace import Status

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


def clean_errors(span: ReadableSpan) -> None:
    """Leaves private answers out of the errors an ended span recorded"""
    span._events = [
        Event(
            event.name,
            without_private_answers(dict(event.attributes or {})),
            event.timestamp,
        )
        for event in span.events
    ]
    span._status = Status(
        span.status.status_code, without_private_answers(span.status.description)
    )
