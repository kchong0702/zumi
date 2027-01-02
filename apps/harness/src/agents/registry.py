from collections.abc import Mapping
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.agents.prompt import is_active
from src.core.config import (
    _ROOT_PATH,
    AgentSettings,
    Family,
    ModelChoiceSettings,
    ModelSettings,
    Provider,
    ReasoningEffort,
)


class AgentProfile(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    skills: Path | None = None
    """The agent's skills folder, from the app folder; None reads skills/ beside profile.yaml"""

    tool_description_overrides: dict[str, str] = Field(default_factory=dict)
    """Descriptions that replace a tool's own, by tool name"""

    recursion_limit: int | None = Field(default=None, gt=0)
    """Most steps one turn of the agent may take, served on its own or as a subagent;
    None keeps deepagents' default"""

    @field_validator("skills")
    @classmethod
    def _from_app_folder(cls, path: Path | None) -> Path | None:
        """Reads a relative path from the app folder"""
        return path if path is None or path.is_absolute() else _ROOT_PATH / path


class Agent(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str
    """Agent name, such as sothoth"""

    folder: Path
    """Holds profile.yaml, prompts/ and the agent's own skills/"""

    model: str
    """Exact model the agent runs on, such as gpt-6-luna"""

    model_family: Family
    """Who made the model, such as openai"""

    model_provider: Provider
    """Where the model's calls go, such as gateway"""

    max_tokens: int | None
    """Most tokens one call of the agent's model may write; None keeps the model's
    own"""

    reasoning_effort: ReasoningEffort
    """How hard the agent's model, fallbacks and choices reason before answering"""

    fallbacks: tuple[str, ...]
    """Models tried in turn once a model call's retries run out"""

    choices: dict[str, ModelChoiceSettings]
    """Models the model router may run the agent on, by name"""

    profile: AgentProfile
    """The agent's own settings, from its profile.yaml"""

    @property
    def system_prompt(self) -> Path:
        """The agent's system prompt file: system.<model_family>.md when there is an
        active one, else system.md"""
        variant = self.folder / f"prompts/system.{self.model_family}.md"
        if variant.is_file() and is_active(variant):
            return variant
        return self.folder / "prompts/system.md"

    @property
    def skills(self) -> Path:
        """The agent's skills folder"""
        return self.profile.skills or self.folder / "skills"

    @classmethod
    def load(cls, settings: AgentSettings, model: ModelSettings) -> Self:
        """Reads an agent's profile.yaml, for the model its settings name"""
        return cls(
            name=settings.name,
            folder=settings.path.parent,
            model=settings.model,
            model_family=model.family,
            model_provider=model.provider,
            max_tokens=settings.max_tokens,
            reasoning_effort=settings.reasoning_effort,
            fallbacks=settings.fallbacks,
            choices=settings.choices,
            profile=AgentProfile.model_validate(
                yaml.safe_load(settings.path.read_text())
            ),
        )


def load_agents(
    agents: tuple[AgentSettings, ...], models: Mapping[str, ModelSettings]
) -> dict[str, Agent]:
    """Every agent the settings list, by name, each on one of models"""
    return {
        settings.name: Agent.load(settings, models[settings.model])
        for settings in agents
    }
