import json

from pydantic import JsonValue

from src.infrastructure import PRIVATE


def dump_target(target: dict[str, JsonValue]) -> str:
    """target as JSON inside a tag that keeps it out of traces, empty for none"""
    if not target:
        return ""
    dumped = json.dumps(target).replace("</", "<\\/")
    return f"<target {PRIVATE}>\n{dumped}\n</target>"


def load_target(dumped: str) -> dict[str, JsonValue] | None:
    """The target dump_target wrote, none when there was none"""
    return json.loads(dumped.splitlines()[1]) if dumped else None
