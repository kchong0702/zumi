from collections.abc import Sequence
from pathlib import Path
from string import Template
from typing import Annotated

from deepagents import FilesystemPermission
from deepagents.middleware.subagents import SubAgent
from langchain.agents.middleware import (
    AgentMiddleware,
    ToolCallLimitMiddleware,
)
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field

from src.agents.prompt import read_prompt
from src.agents.sothoth.middlewares.deep_research import RESEARCHER
from src.agents.sothoth.middlewares.note_plan_middleware import EVIDENCE
from src.core.config import ResearchLimitSettings


class Finding(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    finding: str = Field(min_length=1)
    """What the lines say about the sub-question, in a sentence or two"""

    evidence: list[Annotated[str, Field(pattern=EVIDENCE)]] = Field(min_length=1)
    """The snapshot lines it rests on, each as src_7f3a9c2e81b4:12-14, or
    src_7f3a9c2e81b4:12 for one line"""


class Findings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    findings: list[Finding]
    """What the sources you read say about the sub-question, none when no source you
    read answers it"""


def researcher_subagent(
    model: BaseChatModel,
    tools: Sequence[BaseTool],
    middleware: Sequence[AgentMiddleware],
    limits: ResearchLimitSettings,
    max_cited_lines: int,
    model_middleware: Sequence[AgentMiddleware] = (),
) -> SubAgent:
    """The researcher on model with tools, middleware and, last, model_middleware, which
    researches one sub-question within its own call limits and returns its findings,
    each evidence range at most max_cited_lines lines"""
    return {
        "name": RESEARCHER,
        "description": "Researches one sub-question of a started deep research plan "
        "on its own, within its own searches and page reads, and returns its findings: "
        "what the sources say, each with the snapshot lines it rests on",
        "system_prompt": Template(
            read_prompt(Path(__file__).parent / "prompts/system.md")
        ).substitute(
            max_searches=limits.researcher_max_searches,
            max_page_reads=limits.researcher_max_page_reads,
            max_cited_lines=max_cited_lines,
        ),
        "model": model,
        "tools": list(tools),
        "skills": ["/find-sources/"],
        "permissions": [
            FilesystemPermission(operations=["write"], paths=["/**"], mode="deny")
        ],
        "middleware": [
            *middleware,
            ToolCallLimitMiddleware(
                tool_name="web_search",
                run_limit=limits.researcher_max_searches,
                exit_behavior="continue",
            ),
            *(
                ToolCallLimitMiddleware(
                    tool_name=tool,
                    run_limit=limits.researcher_max_page_reads,
                    exit_behavior="continue",
                )
                for tool in ("fetch_source", "browser_navigate")
            ),
            *model_middleware,
        ],
        "response_format": ToolStrategy(Findings),
    }
