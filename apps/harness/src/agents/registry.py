from pathlib import Path
from typing import Self

import yaml
from deepagents import HarnessProfileConfig, register_harness_profile
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.agents.prompt import is_active
from src.clients.llm_providers import PROVIDERS
from src.core.config import _ROOT_PATH, AgentSettings, Family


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
    """Holds profile.yaml, system.md and the agent's own skills/"""

    family: Family
    """Model family the model belongs to, such as openai"""

    model: str
    """Exact model the agent runs on, such as gpt-6-luna"""

    profile: AgentProfile
    """The agent's own settings, from its profile.yaml"""

    @property
    def model_provider(self) -> str:
        """The provider the agent's model family runs on"""
        return PROVIDERS[self.family]

    @property
    def system_prompt(self) -> Path:
        """The agent's system prompt file: system.<model_provider>.md when there is an
        active one, else system.md"""
        variant = self.folder / f"system.{self.model_provider}.md"
        if variant.is_file() and is_active(variant):
            return variant
        return self.folder / "system.md"

    @property
    def skills(self) -> Path:
        """The agent's skills folder"""
        return self.profile.skills or self.folder / "skills"

    @classmethod
    def load(cls, settings: AgentSettings) -> Self:
        """Reads an agent's profile.yaml for the model and family its settings name"""
        return cls(
            name=settings.name,
            folder=settings.path.parent,
            family=settings.family,
            model=settings.model,
            profile=AgentProfile.model_validate(
                yaml.safe_load(settings.path.read_text())
            ),
        )


def load_agents(agents: tuple[AgentSettings, ...]) -> dict[str, Agent]:
    """Every agent the settings list, by name"""
    return {settings.name: Agent.load(settings) for settings in agents}


def register_harness_profiles(path: Path) -> None:
    """Registers each model's harness profile in path, by provider or
    provider:model; the app does it once at startup, before building any agent"""
    for key, profile in yaml.safe_load(path.read_text()).items():
        register_harness_profile(key, HarnessProfileConfig.from_dict(profile))
