import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import cache
from pathlib import Path
from string import Template
from typing import Any, Literal, NotRequired, TypedDict, override

import httpx
import structlog
from anthropic import AnthropicError
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    hook_config,
)
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from openai import OpenAIError

from src.agents.prompt import read_prompt
from src.agents.sothoth.check_support import SupportVerdict
from src.agents.sothoth.deep_research import (
    DeepResearchState,
    ResearchPlan,
    SubQuestionMark,
)
from src.agents.sothoth.errors import AnswerUnfinished
from src.agents.sothoth.sources_middleware import SourcesState
from src.agents.sothoth.untrusted import untrusted
from src.core.config import CompletionGateSettings
from src.infrastructure.sources import Claim, SourceReader, claims, fenced

UNVERIFIED = "[unverified]"
"""What follows each claim of the answer the user sees that failed the gate, but a
fenced code block"""

NOTICE = "Couldn't verify:"
"""What starts the paragraph the gate puts first in an answer it shows with claims
that failed it, listing each of them"""

TOO_LONG = "This answer was too long to check; none of it is verified."
"""The paragraph the gate puts first in an answer it shows with more characters than
it checks, in place of listing the whole answer"""

_MARKER = re.compile(rf"(?<![ \t])[ \t]*{re.escape(UNVERIFIED)}")
"""UNVERIFIED in an answer, with the spaces and tabs before it, matched only from the
first of them, so a long run of them is read once"""

GateCheck = Literal[
    "answer_unfinished",
    "answer_length",
    "citation_format",
    "source_read",
    "quote_exists",
    "supported",
    "support_unchecked",
    "plan_covered",
    "note_written",
]
"""A check of the gate; answer_unfinished is the answer being empty or cut off, with
no normalized_finish_reason or one but stop or tool_call, answer_length is it holding
more claims or characters than the gate checks, support_unchecked is the support
check failing to run, plan_covered checks each sub-question of a deep research plan
is marked and note_written that the run wrote the plan's note in the wiki"""

UNCOVERED = "The parts of the research plan this report leaves undone:"
"""What heads the list of planned sub-questions still unmarked, and the note still
unwritten, after the repairs"""

CheckSupport = Callable[[str, Sequence[str]], Awaitable[SupportVerdict]]
"""Whether the source lines a claim cites support it"""

WrittenPages = Callable[[], Awaitable[frozenset[str]]]
"""The files the run wrote in the wiki, by their paths from its root"""


class ClaimFailure(TypedDict):
    check: GateCheck
    """The check the claim failed"""

    reason: str
    """Why, in words the research agent reads"""


class CheckedClaim(TypedDict):
    claim: str
    """The sentence or fenced code block, as the answer writes it"""

    failures: list[ClaimFailure]
    """The checks it failed, none when it passed"""


class GateRound(TypedDict):
    outcome: Literal["passed", "sent_back", "unverified"]
    """Whether the answer passed, was sent back to fix its failing claims, or was
    shown with them marked unverified"""

    claims: list[CheckedClaim]
    """Every claim of the answer, as checked"""


class GateState(SourcesState, DeepResearchState):
    completion_gate: NotRequired[list[GateRound]]
    """The gate's rounds on this research call's answers, in order"""


@cache
def _gate_prompt() -> Template:
    """What the model is told about the checks its answer must pass"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


@cache
def _repair_prompt() -> Template:
    """What the model is told when it is sent back to fix failing claims"""
    return Template(read_prompt(Path(__file__).with_name("completion_gate_repair.md")))


@cache
def _unfinished_prompt() -> str:
    """What the model is told when its answer is empty or cut off"""
    return read_prompt(Path(__file__).with_name("completion_gate_unfinished.md"))


@cache
def _shorten_prompt() -> Template:
    """What the model is told when its answer is too long to check"""
    return Template(read_prompt(Path(__file__).with_name("completion_gate_shorten.md")))


def _code_failures(
    claim: Claim, snapshots: Mapping[str, Sequence[str]], max_lines: int
) -> list[ClaimFailure]:
    """Why claim fails the code checks: each source id written as a citation naming
    at most max_lines lines, of a snapshot in snapshots, that has those lines"""
    failures: list[ClaimFailure] = [
        {
            "check": "citation_format",
            "reason": f"{stray} isn't written as [src_<12 hex digits>:<line>] or "
            "[src_<12 hex digits>:<first line>-<last line>]",
        }
        for stray in claim.stray_ids
    ]
    for citation in claim.citations:
        lines = snapshots.get(citation.source_id)
        if citation.first < 1 or citation.last < citation.first:
            failures.append(
                {
                    "check": "citation_format",
                    "reason": f"{citation.written} names no line: lines count from 1, "
                    "and a range ends after it starts",
                }
            )
        elif citation.last - citation.first >= max_lines:
            failures.append(
                {
                    "check": "citation_format",
                    "reason": f"{citation.written} names "
                    f"{citation.last - citation.first + 1} lines, more than {max_lines}",
                }
            )
        elif lines is None:
            failures.append(
                {
                    "check": "source_read",
                    "reason": f"{citation.source_id} wasn't read with fetch_source in "
                    "this turn",
                }
            )
        elif citation.last > len(lines):
            failures.append(
                {
                    "check": "quote_exists",
                    "reason": f"{citation.written} names a line {citation.source_id} "
                    f"doesn't have: it has {len(lines)}",
                }
            )
    return failures


def _plan_failures(
    plan: ResearchPlan,
    marks: Mapping[str, SubQuestionMark],
    snapshots: Mapping[str, Sequence[str]],
    max_lines: int,
) -> list[CheckedClaim]:
    """Each sub-question of the plan with no mark, or marked answered with a citation
    that fails the code checks or names no line, with why"""
    checked: list[CheckedClaim] = []
    for number, question in enumerate(plan["sub_questions"], 1):
        mark = marks.get(str(number))
        failures: list[ClaimFailure] = []
        if mark is None:
            failures = [
                {
                    "check": "plan_covered",
                    "reason": f"Sub-question {number} isn't marked answered or "
                    "not_found with mark_sub_question",
                }
            ]
        elif mark["citation"] is not None:
            cited = claims(mark["citation"])
            failures = [
                failure
                for claim in cited
                for failure in _code_failures(claim, snapshots, max_lines)
            ]
            if not failures and not any(claim.citations for claim in cited):
                failures = [
                    {
                        "check": "plan_covered",
                        "reason": f"Sub-question {number} is marked answered with "
                        "no citation of a line, written as [src_<12 hex digits>:<line>]",
                    }
                ]
        if failures:
            checked.append(
                {"claim": f"Sub-question {number}: {question}", "failures": failures}
            )
    return checked


def _notice(failing: Sequence[str], max_chars: int) -> str:
    """A first paragraph starting with NOTICE that lists each claim of failing as
    inline code on one line, TOO_LONG when one has more than max_chars characters,
    none when failing is empty"""
    if not failing:
        return ""
    if any(len(claim) > max_chars for claim in failing):
        return f"{TOO_LONG}\n\n"
    codes: list[str] = []
    for claim in failing:
        line = " ".join(claim.splitlines())
        fence = "`" * (max(map(len, re.findall("`+", line)), default=0) + 1)
        codes.append(f"{fence} {line} {fence}")
    return f"{NOTICE} {', '.join(codes)}\n\n"


def _unmarked(answer: str, notice: str) -> str:
    """answer with notice removed from its start, and every UNVERIFIED but those in
    fenced code"""
    answer = answer.removeprefix(notice)
    kept = ""
    end = 0
    for first, last in fenced(answer):
        kept += _MARKER.sub("", answer[end:first]) + answer[first:last]
        end = last
    return kept + _MARKER.sub("", answer[end:])


def _marked(
    answer: str, failing: Sequence[Claim], uncovered: Sequence[str], max_chars: int
) -> str:
    """answer with UNVERIFIED after each failing claim but a fenced code block, each
    of uncovered listed under UNCOVERED after it with UNVERIFIED, and when any fails or
    is uncovered, a first paragraph listing each one as inline code on one line, or
    TOO_LONG when one has more than max_chars characters"""
    blocks = fenced(answer)
    for claim in sorted(failing, key=lambda claim: claim.end, reverse=True):
        if not any(first < claim.end <= last for first, last in blocks):
            answer = f"{answer[: claim.end]} {UNVERIFIED}{answer[claim.end :]}"
    if uncovered:
        answer += f"\n\n{UNCOVERED}\n" + "\n".join(
            f"- {claim} {UNVERIFIED}" for claim in uncovered
        )
    return _notice([*(claim.text for claim in failing), *uncovered], max_chars) + answer


class CompletionGateMiddleware(AgentMiddleware[GateState]):
    state_schema = GateState

    def __init__(
        self,
        reader: SourceReader,
        check_support: CheckSupport,
        settings: CompletionGateSettings,
        written: WrittenPages | None,
    ) -> None:
        """Checks each claim of the agent's answer when it ends, in code and then with
        check_support, and in a run with the wiki that a deep research report is in
        its plan's note, sends the agent back to fix what fails, and marks what still
        fails unverified"""
        super().__init__()
        self._reader = reader
        """Reads the research call's snapshots from the ledger"""

        self._check_support = check_support
        """The support check"""

        self._settings = settings
        """How many lines a citation names, how often the agent is sent back, how
        many support checks run at once and how long an answer may be to be checked"""

        self._written = written
        """The files the run wrote in its wiki, none for a run without the wiki"""

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Adds the gate's prompt to the system prompt"""
        prompt = _gate_prompt().substitute(
            max_cited_lines=self._settings.max_cited_lines,
            max_claims=self._settings.max_claims,
            max_answer_chars=self._settings.max_answer_chars,
        )
        return await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        {"type": "text", "text": f"\n\n{prompt}"},
                    ]
                )
            )
        )

    @override
    async def abefore_agent(
        self, state: GateState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts the research call with no rounds of the gate"""
        return {"completion_gate": []}

    async def _checked(
        self,
        claim: Claim,
        snapshots: Mapping[str, Sequence[str]],
        slots: asyncio.Semaphore,
        judged: Mapping[str, list[ClaimFailure]],
    ) -> CheckedClaim:
        """claim with the code checks' failures, or else the support check's: the one
        judged holds for the same text, or one run once slots has room"""
        failures = _code_failures(claim, snapshots, self._settings.max_cited_lines)
        if failures:
            return {"claim": claim.text, "failures": failures}
        if claim.text in judged:
            return {"claim": claim.text, "failures": judged[claim.text]}
        try:
            async with slots:
                verdict = await self._check_support(
                    claim.text,
                    [
                        f"[{citation.source_id}:{line}] "
                        f"{snapshots[citation.source_id][line - 1]}"
                        for citation in claim.citations
                        for line in range(citation.first, citation.last + 1)
                    ],
                )
        except (ValueError, OpenAIError, AnthropicError, httpx.HTTPError):
            structlog.stdlib.get_logger().exception("the support check failed")
            return {
                "claim": claim.text,
                "failures": [
                    {
                        "check": "support_unchecked",
                        "reason": "The support check could not run",
                    }
                ],
            }
        if verdict.verdict == "unsupported":
            return {
                "claim": claim.text,
                "failures": [{"check": "supported", "reason": verdict.reason}],
            }
        return {"claim": claim.text, "failures": []}

    @override
    @hook_config(can_jump_to=["model"])
    async def aafter_agent(
        self, state: GateState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Checks the answer's claims and plan, sending the model back to fix failures,
        or an answer unfinished or too long, while repairs are left, else marking them
        unverified or raising AnswerUnfinished"""
        if state.get("deep_research") and state.get("research_plan") is None:
            return None
        answer = state["messages"][-1]
        rounds = state.get("completion_gate", [])
        listed = next(
            (
                [claim["claim"] for claim in round_["claims"] if claim["failures"]]
                for round_ in reversed(rounds)
                if round_["outcome"] == "unverified"
            ),
            [],
        )
        text = _unmarked(answer.text, _notice(listed, self._settings.max_answer_chars))
        repairs = sum(round_["outcome"] == "sent_back" for round_ in rounds)
        if not text.strip() or answer.response_metadata.get(
            "normalized_finish_reason"
        ) not in ("stop", "tool_call"):
            if repairs >= self._settings.max_repairs:
                raise AnswerUnfinished
            return {
                "completion_gate": [
                    *rounds,
                    {
                        "outcome": "sent_back",
                        "claims": [
                            {
                                "claim": text.strip(),
                                "failures": [
                                    {
                                        "check": "answer_unfinished",
                                        "reason": "The answer is empty or was cut off "
                                        "before it ended normally",
                                    }
                                ],
                            }
                        ],
                    },
                ],
                "messages": [HumanMessage(_unfinished_prompt())],
                "jump_to": "model",
            }
        snapshots = await self._reader.snapshots(state["scope_id"])
        plan = state.get("research_plan")
        uncovered = (
            []
            if plan is None
            else _plan_failures(
                plan,
                state.get("plan_marks", {}),
                snapshots,
                self._settings.max_cited_lines,
            )
        )
        if (
            plan is not None
            and self._written is not None
            and plan["note"] not in await self._written()
        ):
            uncovered.append(
                {
                    "claim": f"The note {plan['note']}",
                    "failures": [
                        {
                            "check": "note_written",
                            "reason": f"The report isn't written into the plan's note: "
                            f"write it into /wiki/{plan['note']}, updating the page "
                            "when it is there and creating it when it isn't",
                        }
                    ],
                }
            )
        found = (
            [
                Claim(
                    text=text.strip(),
                    end=len(text.rstrip()),
                    citations=(),
                    stray_ids=(),
                )
            ]
            if len(text) > self._settings.max_answer_chars
            else await asyncio.to_thread(claims, text)
        )
        if (
            len(text) > self._settings.max_answer_chars
            or len(found) > self._settings.max_claims
        ):
            checked: list[CheckedClaim] = [
                {
                    "claim": claim.text,
                    "failures": [
                        {
                            "check": "answer_length",
                            "reason": "The answer has more than "
                            f"{self._settings.max_claims} claims or "
                            f"{self._settings.max_answer_chars} characters",
                        }
                    ],
                }
                for claim in found
            ]
            if repairs < self._settings.max_repairs:
                return {
                    "completion_gate": [
                        *rounds,
                        {"outcome": "sent_back", "claims": [*checked, *uncovered]},
                    ],
                    "messages": [
                        HumanMessage(
                            _shorten_prompt().substitute(
                                max_claims=self._settings.max_claims,
                                max_answer_chars=self._settings.max_answer_chars,
                            )
                        )
                    ],
                    "jump_to": "model",
                }
        else:
            judged = {
                claim["claim"]: claim["failures"]
                for round_ in rounds
                for claim in round_["claims"]
                if all(failure["check"] == "supported" for failure in claim["failures"])
            }
            slots = asyncio.Semaphore(self._settings.max_concurrent_checks)
            checked = await asyncio.gather(
                *(self._checked(claim, snapshots, slots, judged) for claim in found)
            )
            fixable = [
                claim
                for claim in [*checked, *uncovered]
                if any(
                    failure["check"] != "support_unchecked"
                    for failure in claim["failures"]
                )
            ]
            if fixable and repairs < self._settings.max_repairs:
                return {
                    "completion_gate": [
                        *rounds,
                        {"outcome": "sent_back", "claims": [*checked, *uncovered]},
                    ],
                    "messages": [
                        HumanMessage(
                            _repair_prompt().substitute(
                                failures="\n".join(
                                    f"- {claim['claim']}\n  "
                                    + "; ".join(
                                        untrusted("reason", failure["reason"])
                                        if failure["check"] == "supported"
                                        else failure["reason"]
                                        for failure in claim["failures"]
                                    )
                                    for claim in fixable
                                ),
                                max_cited_lines=self._settings.max_cited_lines,
                            )
                        )
                    ],
                    "jump_to": "model",
                }
        failing = [
            claim
            for claim, result in zip(found, checked, strict=True)
            if result["failures"]
        ]
        marked = await asyncio.to_thread(
            _marked,
            text,
            failing,
            [claim["claim"] for claim in uncovered],
            self._settings.max_answer_chars,
        )
        return {
            "completion_gate": [
                *rounds,
                {
                    "outcome": "unverified" if failing or uncovered else "passed",
                    "claims": [*checked, *uncovered],
                },
            ],
            **(
                {}
                if marked == answer.text
                else {"messages": [answer.model_copy(update={"content": marked})]}
            ),
        }
