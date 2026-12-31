from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal
from pathlib import Path
from string import Template
from typing import Annotated, Any, override

from deepagents import FilesystemPermission
from deepagents.middleware.subagents import SubAgent
from langchain.agents.middleware import (
    AgentMiddleware,
    ToolCallLimitMiddleware,
    ToolCallRequest,
)
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime
from langgraph.types import Command, Overwrite
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.prompt import read_prompt
from src.agents.sothoth.deep_research import RESEARCHER
from src.agents.sothoth.note_plan_middleware import (
    EVIDENCE,
    FoundLinesState,
    evidence_lines,
)
from src.agents.sothoth.research_limits_middleware import ResearcherLimitsMiddleware
from src.core.config import DeepResearchSettings, SpendSettings
from src.infrastructure.sources import SourceReader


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
    deep: DeepResearchSettings,
    max_cited_lines: int,
    spend: SpendSettings,
    run_spent: Callable[[], Awaitable[Decimal]],
    spent_today: Callable[[], Awaitable[Decimal]],
    model_middleware: Sequence[AgentMiddleware] = (),
) -> SubAgent:
    """The researcher on model with tools, middleware and, last, model_middleware, which researches one
    sub-question within its own search and page read limits and deep research's time
    and spend limits, and returns its findings, each evidence range at most
    max_cited_lines lines"""
    return {
        "name": RESEARCHER,
        "description": "Researches one sub-question of a started deep research plan "
        "on its own, within its own searches and page reads, and returns its findings: "
        "what the sources say, each with the snapshot lines it rests on",
        "system_prompt": Template(
            read_prompt(Path(__file__).with_suffix(".md"))
        ).substitute(
            max_searches=deep.subagent_max_searches,
            max_page_reads=deep.subagent_max_page_reads,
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
            ResearcherLimitsMiddleware(deep, spend, run_spent, spent_today),
            ToolCallLimitMiddleware(
                tool_name="web_search", run_limit=deep.subagent_max_searches
            ),
            *model_middleware,
        ],
        "response_format": ToolStrategy(Findings),
    }


class FindingsMiddleware(AgentMiddleware[FoundLinesState]):
    state_schema = FoundLinesState

    def __init__(self, reader: SourceReader, max_cited_lines: int) -> None:
        """Shows the agent each researcher's findings with the lines they rest on, each
        evidence range at most max_cited_lines lines, and keeps those lines, which deep
        research's note may rest on"""
        super().__init__()
        self._reader = reader
        """Reads and records the run's sources"""

        self._max_cited_lines = max_cited_lines
        """Most lines one evidence range may name"""

    @override
    async def abefore_agent(
        self, state: FoundLinesState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with no lines found"""
        return {"found_lines": Overwrite([])}

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Runs a researcher and answers with its findings, or that it returned none
        when it ended without them, each with the snapshot lines it rests on, leaving
        out evidence that names no line of a snapshot this research read or more than
        max_cited_lines lines, and keeps the lines shown"""
        result = await handler(request)
        if (
            request.tool_call["name"] != "task"
            or request.tool_call["args"].get("subagent_type") != RESEARCHER
            or not isinstance(result, Command)
            or not isinstance(result.update, dict)
        ):
            return result
        [message] = result.update["messages"]
        try:
            findings = Findings.model_validate_json(message.text)
        except ValidationError:
            return Command(
                update={
                    **result.update,
                    "messages": [
                        ToolMessage(
                            "The researcher returned no findings.",
                            tool_call_id=message.tool_call_id,
                            name=message.name,
                            artifact=message.artifact,
                        )
                    ],
                }
            )
        snapshots = await self._reader.snapshots()
        shown: list[str] = []
        kept: list[str] = []
        left_out: list[str] = []
        too_long: list[str] = []
        for finding in findings.findings:
            lines = {
                item: evidence_lines([item], snapshots) for item in finding.evidence
            }
            rested = {
                item: found
                for item, found in lines.items()
                if found is not None and len(found) <= self._max_cited_lines
            }
            left_out.extend(item for item, found in lines.items() if found is None)
            too_long.extend(
                item
                for item, found in lines.items()
                if found is not None and len(found) > self._max_cited_lines
            )
            if not rested:
                continue
            kept.extend(rested)
            shown.append(
                f"{len(shown) + 1}. {finding.finding}\n"
                + "\n".join(
                    f"{item}\n"
                    + "\n".join(
                        f"{number}: {line}" for (_, number), line in found.items()
                    )
                    for item, found in rested.items()
                )
            )
        return Command(
            update={
                **result.update,
                "found_lines": kept,
                "messages": [
                    ToolMessage(
                        (
                            "The researcher's findings, each with the snapshot lines "
                            "it rests on, which are the only lines deep research's "
                            "note may rest on:\n"
                            + AGENT_TRUST.wrap("task", "\n\n".join(shown), Origin.ai)
                            if shown
                            else "The researcher found nothing that answers it."
                        )
                        + (
                            "\nLeft out, as no line of a snapshot this research read: "
                            + ", ".join(left_out)
                            if left_out
                            else ""
                        )
                        + (
                            f"\nLeft out, as more than {self._max_cited_lines} lines: "
                            + ", ".join(too_long)
                            if too_long
                            else ""
                        ),
                        tool_call_id=message.tool_call_id,
                        name=message.name,
                        artifact=message.artifact,
                    )
                ],
            }
        )
