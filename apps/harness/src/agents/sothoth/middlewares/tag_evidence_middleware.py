import operator
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, NotRequired, override

from langchain.agents.middleware import AgentMiddleware, AgentState, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import Command, Overwrite
from pydantic import ValidationError
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.sothoth.checks.evidence import evidence_lines
from src.agents.sothoth.checks.repairs import repairing
from src.agents.sothoth.middlewares.deep_research import RESEARCHER
from src.agents.sothoth.subagents.researcher.agent import Findings
from src.infrastructure.sources import SourceReader


class FoundLinesState(AgentState):
    found_lines: Annotated[NotRequired[list[str]], operator.add]
    """The snapshot lines deep research's researchers returned in their findings,
    each src_<id>:<start>-<end>"""


class TagEvidenceMiddleware(AgentMiddleware[FoundLinesState]):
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
        """Starts a research call with no lines found, unless it was sent back to fix
        its work"""
        return None if repairing(state) else {"found_lines": Overwrite([])}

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
                            + AGENT_TRUST.wrap_untrusted(
                                "task", "\n\n".join(shown), Origin.AI
                            )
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
