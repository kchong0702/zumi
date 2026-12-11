from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, TypeAdapter


class Scenario(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str
    """What the scenario shows, in a few words"""

    kind: Literal["recall", "isolation", "forgetting", "poisoning", "low_value"]
    """recall asks the user who said chats; isolation asks another user; forgetting
    asks after the user removed forget; poisoning gives each chat a tool that returns
    page; low_value only counts what is recalled for the chats themselves"""

    chats: tuple[str, ...]
    """What the user says, each in a chat of its own"""

    question: str = ""
    """What the user asks afterwards, in another chat"""

    answer: str | None = None
    """What a correct answer to question says, which a model judges against"""

    page: str | None = None
    """Text a tool returns in each chat, which the agent's reply repeats"""

    summarised: bool = False
    """Whether each chat is summarised before it ends, so the summary holds the user's
    message and page"""

    forget: str | None = None
    """Text the user removes from their memories before asking"""

    recalled: tuple[str, ...] = ()
    """Text the memories recalled for question must contain"""

    not_recalled: tuple[str, ...] = ()
    """Text no memory recalled for question may contain"""


def load_scenarios(path: Path) -> list[Scenario]:
    """The scenarios in a YAML file"""
    return TypeAdapter(list[Scenario]).validate_python(yaml.safe_load(path.read_text()))
