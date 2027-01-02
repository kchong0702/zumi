import re
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError

live_prompts: dict[Path, str] = {}
"""The production text MLflow last gave for each prompt file"""


class PromptMeta(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    version: str = Field(pattern=r"^\d+\.\d+$")
    """The prompt's version, such as 1.0, raised with each change"""

    description: str
    """What the prompt is for"""

    author: str
    """Who last changed it"""

    date: date
    """When it last changed"""

    status: Literal["active", "archived"]
    """active is in use; archived is kept for its history and refused"""

    @field_validator("version", mode="before")
    @classmethod
    def _quoted(cls, version: object) -> str:
        """Refuses a version YAML read as a number, which turns 1.10 into 1.1"""
        if not isinstance(version, str):
            raise PydanticCustomError(
                "unquoted_version", 'quote the version, as in version: "1.0"'
            )
        return version


def read_file(path: Path) -> tuple[PromptMeta, str]:
    """The prompt file's YAML front matter, and the text after it"""
    found = re.fullmatch(r"---\n(.*?)\n---(?:\n(.*))?", path.read_text(), re.DOTALL)
    if found is None:
        raise ValueError(f"{path} doesn't start with --- front matter")
    return PromptMeta.model_validate(yaml.safe_load(found[1])), (found[2] or "").strip()


def is_active(path: Path) -> bool:
    """Whether the prompt file's front matter says it is in use"""
    return read_file(path)[0].status == "active"


def prompt_version(path: Path) -> str:
    """The version the prompt file's front matter gives"""
    return read_file(path)[0].version


def read_prompt(path: Path) -> str:
    """The prompt's production text once MLflow gave it, else the file's; raises
    ValueError for an archived file"""
    if path in live_prompts:
        return live_prompts[path]
    meta, text = read_file(path)
    if meta.status == "archived":
        raise ValueError(f"{path} is archived")
    return text
