import asyncio
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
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
from pydantic import ValidationError
from z0_guardrail import untrusted

from src.agents.prompt import read_prompt
from src.agents.sothoth.checks.check_support import SupportVerdict
from src.agents.sothoth.errors import AnswerUnfinished
from src.agents.sothoth.middlewares.deep_research import (
    DeepResearchState,
    ResearchPlan,
    SubQuestionMark,
)
from src.agents.sothoth.middlewares.sources_middleware import (
    SourcesState,
    without_source_list,
)
from src.core.config import CompletionGateSettings
from src.infrastructure import log_check
from src.infrastructure.experiments import rendered
from src.infrastructure.sources import (
    Claim,
    SourceReader,
    claims,
    controls,
    decimal,
    fenced,
    numbers,
    result_values,
)

UNVERIFIED = "[unverified]"
"""What follows each claim of the answer the user sees that failed the gate, but a
fenced code block"""

NOTICE = "Couldn't verify:"
"""What starts the paragraph the gate puts first in an answer it shows with claims
that failed it, listing each of them, and each rubric item a deep research report's
grade still failed when grading stopped"""

TOO_LONG = "This answer was too long to check; none of it is verified."
"""The paragraph the gate puts first in an answer it shows with more characters than
it checks, in place of listing the whole answer"""

_WRITTEN = re.compile(
    rf"(?<![ \t])[ \t]*{re.escape(UNVERIFIED)}|\u2066-?[0-9]+(?:\.[0-9]+)?"
    r"(?:e[-+][0-9]+)?\u2069 (?=\[run_[0-9]+:)"
)
"""What the gate writes in an answer: UNVERIFIED, with the spaces and tabs before it,
matched only from the first of them, so a long run of them is read once, and a cited
result's value, inside its isolate, before the citation"""

GateCheck = Literal[
    "answer_unfinished",
    "answer_length",
    "citation_format",
    "direction_control",
    "source_read",
    "quote_exists",
    "experiment_honesty",
    "supported",
    "support_unchecked",
    "not_retracted",
    "retraction_unchecked",
    "plan_covered",
    "plan_answered",
    "note_written",
    "rubric_met",
]
"""A check of the gate; answer_unfinished is the answer being empty or cut off, with
no normalized_finish_reason or one but stop or tool_call, answer_length is it holding
more claims or characters than the gate checks, support_unchecked is the support
check failing to run, not_retracted checks that Crossref records no cited DOI
retracted and retraction_unchecked is Crossref failing to answer, plan_covered checks
each sub-question of a deep research plan is marked, plan_answered that none is marked
not_found, note_written that the run wrote the plan's note in the wiki and rubric_met,
which the grader adds, that the report's last grade found no rubric item missing"""

Retraction = Literal["retracted", "not_retracted", "not_applicable", "unchecked"]
"""What Crossref says of a cited source's DOI: not_applicable for a source with no
DOI or one Crossref holds no record of, unchecked when Crossref failed to answer"""

CheckSupport = Callable[[str, Sequence[str]], Awaitable[SupportVerdict]]
"""Whether the source lines a claim cites support it"""

Retracted = Callable[[str], Awaitable[bool | None]]
"""Whether Crossref records a DOI retracted, none when it holds no record of it"""

WrittenPages = Callable[[], Awaitable[frozenset[str]]]
"""The files the run wrote in the wiki, by their paths from its root"""

Results = Callable[[], Awaitable[Mapping[int, Mapping[str, float]]]]
"""The metrics each experiment run the run's research agent started logged, by
experiment run id"""

_SUPPORT_CHECKS: frozenset[GateCheck] = frozenset({"supported", "support_unchecked"})
"""The checks the support model makes; the others are code checks"""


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

    retractions: dict[str, Retraction]
    """What Crossref says of each source the answer and the plan's marks cite, by
    id"""


class GateState(SourcesState, DeepResearchState):
    completion_gate: NotRequired[list[GateRound]]
    """The gate's rounds on this research call's answers, in order"""

    answered_in_code: NotRequired[bool]
    """Whether code, not the model, wrote the research call's answer, which the gate
    then doesn't check"""


@cache
def _gate_prompt() -> Template:
    """What the model is told about the checks its answer must pass"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/checks/completion_gate.md")
    )


@cache
def _repair_prompt() -> Template:
    """What the model is told when it is sent back to fix failing claims"""
    return Template(
        read_prompt(
            Path(__file__).parents[1] / "prompts/checks/completion_gate_repair.md"
        )
    )


@cache
def _deep_repair_prompt() -> Template:
    """What deep research's lead is told when it is sent back to fix failing claims"""
    return Template(
        read_prompt(
            Path(__file__).parents[1] / "prompts/checks/completion_gate_repair_deep.md"
        )
    )


@cache
def _unfinished_prompt() -> str:
    """What the model is told when its answer is empty or cut off"""
    return read_prompt(
        Path(__file__).parents[1] / "prompts/checks/completion_gate_unfinished.md"
    )


@cache
def _shorten_prompt() -> Template:
    """What the model is told when its answer is too long to check"""
    return Template(
        read_prompt(
            Path(__file__).parents[1] / "prompts/checks/completion_gate_shorten.md"
        )
    )


def _honesty_failures(
    claim: Claim,
    cited: Sequence[str],
    logged: Mapping[int, Mapping[str, float]],
    by_value: Mapping[Decimal, Sequence[str]],
) -> list[ClaimFailure]:
    """Why claim fails experiment honesty: each result it cites stands alone, has its
    value shown as plain text and is a metric a run in logged logged, and it types no
    number a run logged, sign aside, that the lines it cites, cited, don't write with
    the same sign; by_value gives the results that logged each value"""
    failures: list[ClaimFailure] = [
        {
            "check": "experiment_honesty",
            "reason": f"{result.written} doesn't stand alone: write it right after "
            "a letter that has case, such as a Latin, Greek or Cyrillic one, and one "
            f"space, as in Accuracy was {result.written}, and end it with a space, a "
            "tab, a line break or the answer's end, with at most one of . , ; ! ? "
            "between; or write it as all of a table cell's text, as in | "
            f"{result.written} |; its value from the run's log is written before it, "
            "so never write it at a line's start, after a list marker, a digit, a "
            "sign, : or =, or in brackets or emphasis",
        }
        for result in claim.results
        if not result.alone
    ]
    failures.extend(
        {
            "check": "experiment_honesty",
            "reason": f"{result.written}'s value wouldn't show as plain text: write it "
            "in a paragraph, a list item, a quote or a table cell, not a heading, "
            "outside emphasis, links and images, in a paragraph or cell with no ~ "
            "outside code, and when the answer cites a result, write no raw HTML, no $ "
            "anywhere in it outside code and no U+E000, a private use character the "
            "check uses, anywhere in it, code included",
        }
        for result in claim.results
        if result.alone and not result.plain
    )
    for result in claim.results:
        metrics = logged.get(result.run)
        if metrics is None:
            failures.append(
                {
                    "check": "experiment_honesty",
                    "reason": f"run_{result.run} isn't a run of run_experiment in "
                    "this turn",
                }
            )
        elif result.metric not in metrics:
            failures.append(
                {
                    "check": "experiment_honesty",
                    "reason": f"run_{result.run} logged no {result.metric}: it logged "
                    + (", ".join(metrics) or "no metrics"),
                }
            )
    quoted = {decimal(number) for line in cited for number in numbers(line)}
    for number in claim.numbers:
        typed = decimal(number)
        if typed is None or typed in quoted:
            continue
        cites = by_value.get(typed.copy_abs(), [])
        if cites:
            failures.append(
                {
                    "check": "experiment_honesty",
                    "reason": f"{number} is the value {' or '.join(cites)} logged: if "
                    "you mean that result, write its citation instead; if not, write "
                    "the number another way, such as in words, or cite source lines "
                    "that write it",
                }
            )
    return failures


def code_failures(
    claim: Claim,
    snapshots: Mapping[str, Sequence[str]],
    logged: Mapping[int, Mapping[str, float]],
    by_value: Mapping[Decimal, Sequence[str]],
    max_lines: int,
    retractions: Mapping[str, Retraction],
) -> list[ClaimFailure]:
    """Why claim fails the code checks: each source id written as a citation naming
    at most max_lines lines, of a snapshot in snapshots, that has those lines and that
    retractions says neither is retracted nor went unchecked, no bidirectional
    control, and experiment honesty against the results in logged, by_value giving
    the results that logged each value"""
    failures: list[ClaimFailure] = [
        {
            "check": "citation_format",
            "reason": f"{stray} isn't written as [run_<id>:<metric>]"
            if stray.lower()[1:].startswith("run_")
            else f"{stray} isn't written as [src_<12 hex digits>:<line>] or "
            "[src_<12 hex digits>:<first line>-<last line>]",
        }
        for stray in claim.stray_ids
    ]
    if claim.direction_controls:
        failures.append(
            {
                "check": "direction_control",
                "reason": "bidirectional controls are written in or around it: "
                f"{', '.join(claim.direction_controls)}; remove them, since they can "
                "show the answer's text in another order than the one checked, and "
                "write none anywhere in the answer, code included, as a character or "
                "as a character reference such as &rlm;",
            }
        )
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
        elif retractions.get(citation.source_id) == "retracted":
            failures.append(
                {
                    "check": "not_retracted",
                    "reason": f"{citation.source_id} is retracted, as Crossref "
                    "records for its DOI",
                }
            )
        elif retractions.get(citation.source_id) == "unchecked":
            failures.append(
                {
                    "check": "retraction_unchecked",
                    "reason": "Crossref couldn't be asked whether "
                    f"{citation.source_id} is retracted",
                }
            )
    cited = [
        line
        for citation in claim.citations
        for line in snapshots.get(citation.source_id, ())[
            max(citation.first, 1) - 1 : citation.last
        ]
    ]
    return [*failures, *_honesty_failures(claim, cited, logged, by_value)]


def _code_checks(
    found: Sequence[Claim],
    snapshots: Mapping[str, Sequence[str]],
    logged: Mapping[int, Mapping[str, float]],
    max_lines: int,
    retractions: Mapping[str, Retraction],
) -> list[list[ClaimFailure]]:
    """Why each claim of found fails the code checks, with retractions for its cited
    sources, finding once the results in logged that logged each value, sign
    aside"""
    by_value: defaultdict[Decimal, list[str]] = defaultdict(list)
    for run, metrics in logged.items():
        for metric, value in metrics.items():
            by_value[Decimal(rendered(value)).copy_abs()].append(
                f"[run_{run}:{metric}]"
            )
    return [
        code_failures(claim, snapshots, logged, by_value, max_lines, retractions)
        for claim in found
    ]


def _edited(text: str, edits: Sequence[tuple[int, int, str]]) -> str:
    """text with each part edits names by where it starts and ends replaced by the
    text edits gives it"""
    parts: list[str] = []
    at = 0
    for start, end, added in sorted(edits):
        parts += [text[at:start], added]
        at = end
    return "".join([*parts, text[at:]])


def _plan_failures(
    plan: ResearchPlan,
    marks: Mapping[str, SubQuestionMark],
    snapshots: Mapping[str, Sequence[str]],
    logged: Mapping[int, Mapping[str, float]],
    max_lines: int,
    retractions: Mapping[str, Retraction],
) -> list[CheckedClaim]:
    """Each sub-question of the plan with no mark, marked not_found, or marked answered
    with a citation that fails the code checks, with the results in logged, or names
    no line, with why"""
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
        elif mark["status"] == "not_found":
            failures = [
                {
                    "check": "plan_answered",
                    "reason": f"Sub-question {number} is marked not_found",
                }
            ]
        elif mark["citation"] is not None:
            cited = claims(mark["citation"])
            failures = [
                failure
                for claim_failures in _code_checks(
                    cited, snapshots, logged, max_lines, retractions
                )
                for failure in claim_failures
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
    """TOO_LONG as a first paragraph when a claim of failing has more than max_chars
    characters, then a paragraph starting with NOTICE that lists each other claim of
    failing as inline code on one line with each bidirectional control written as its
    code point, none when there is none"""
    too_long = any(len(claim) > max_chars for claim in failing)
    codes: list[str] = []
    for claim in failing:
        if len(claim) > max_chars:
            continue
        line = " ".join(claim.splitlines())
        line = _edited(line, controls(line))
        fence = "`" * (max(map(len, re.findall("`+", line)), default=0) + 1)
        codes.append(f"{fence} {line} {fence}")
    return (f"{TOO_LONG}\n\n" if too_long else "") + (
        f"{NOTICE} {', '.join(codes)}\n\n" if codes else ""
    )


def _failing(round_: GateRound) -> list[str]:
    """Each claim round_ checked that failed"""
    return [claim["claim"] for claim in round_["claims"] if claim["failures"]]


def relisted(
    answer: str, last: GateRound, missing: Sequence[str], max_chars: int
) -> tuple[str, GateRound]:
    """answer, as the gate's round last left it, with each rubric item of missing
    listed after what last listed in its first paragraph, and last with them failing
    rubric_met, so the gate's next round removes that paragraph whole"""
    failing = _failing(last) if last["outcome"] == "unverified" else []
    return _notice([*failing, *missing], max_chars) + answer.removeprefix(
        _notice(failing, max_chars)
    ), {
        **last,
        "outcome": "unverified",
        "claims": [
            *last["claims"],
            *(
                {
                    "claim": item,
                    "failures": [
                        {
                            "check": "rubric_met",
                            "reason": "The report's last grade found it missing",
                        }
                    ],
                }
                for item in missing
            ),
        ],
    }


def _unmarked(answer: str, notice: str) -> str:
    """answer with notice removed from its start, and everything else the gate writes
    but what is in fenced code"""
    answer = answer.removeprefix(notice)
    kept = ""
    end = 0
    for first, last in fenced(answer):
        kept += _WRITTEN.sub("", answer[end:first]) + answer[first:last]
        end = last
    return kept + _WRITTEN.sub("", answer[end:])


def _shown(
    answer: str,
    failing: Sequence[Claim],
    uncovered: Sequence[str],
    values: Sequence[tuple[int, str]],
    max_chars: int,
) -> str:
    """answer with each value in values written before the result citation at its
    position, UNVERIFIED after each failing claim but a fenced code block and each
    bidirectional control written as its code point, such as U+202E, so none reorders
    the answer, and when any fails or a part of the plan is uncovered, a first
    paragraph listing each one as inline code on one line, after TOO_LONG in place of
    one with more than max_chars characters"""
    blocks = fenced(answer)
    return _notice(
        [*(claim.text for claim in failing), *uncovered], max_chars
    ) + _edited(
        answer,
        [
            *((at, at, f"{value} ") for at, value in values),
            *(
                (claim.end, claim.end, f" {UNVERIFIED}")
                for claim in failing
                if not any(first < claim.end <= last for first, last in blocks)
            ),
            *controls(answer),
        ],
    )


def _failures_of(checked: Sequence[CheckedClaim], support: bool) -> str:
    """Each claim of checked failing a support check, or a code check when support is
    false, on a line with why"""
    return "\n".join(
        f"- {claim['claim']}: {failure['check']}, {failure['reason']}"
        for claim in checked
        for failure in claim["failures"]
        if (failure["check"] in _SUPPORT_CHECKS) == support
    )


def _log_checks(checked: Sequence[CheckedClaim], support_model: str | None) -> None:
    """Logs whether every claim of checked passed the code checks, and, given the
    model that made them, the support checks, as feedback on the run's trace"""
    for name, support, model in (
        ("code_checks", False, None),
        *((("support_check", True, support_model),) if support_model else ()),
    ):
        failing = _failures_of(checked, support)
        log_check(name, not failing, failing or "Every claim passed", model)


class CompletionGateMiddleware(AgentMiddleware[GateState]):
    state_schema = GateState

    def __init__(
        self,
        reader: SourceReader,
        check_support: CheckSupport,
        retracted: Retracted,
        results: Results,
        settings: CompletionGateSettings,
        written: WrittenPages | None,
    ) -> None:
        """Checks each claim of the agent's answer when it ends, in code, with
        retracted for each cited DOI and results for each cited experiment result, and
        then with check_support, and in a run with the wiki that a deep research report
        is in its plan's note, sends the agent back to fix what fails, marks what still
        fails unverified and writes each cited result's value"""
        super().__init__()
        self._reader = reader
        """Reads the run's snapshots from the ledger"""

        self._results = results
        """Reads the run's experiment results"""

        self._check_support = check_support
        """The support check"""

        self._retracted = retracted
        """Asks Crossref whether a DOI is retracted"""

        self._settings = settings
        """How many lines a citation names, how often the agent is sent back, how
        many support checks run at once and how long an answer may be to be checked"""

        self._written = written
        """The files the run wrote in its wiki, none for a run without the wiki"""

        self._answers: dict[str, bool | None] = {}
        """What Crossref answered of each DOI this run asked about, so it is asked
        once"""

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
        """Starts the research call with no rounds of the gate and no answer written in
        code"""
        return {"completion_gate": [], "answered_in_code": False}

    async def _retraction(self, doi: str | None) -> Retraction:
        """What Crossref says of doi, not_applicable for none, asking it only when it
        hasn't answered of doi in this run"""
        if doi is None:
            return "not_applicable"
        if doi not in self._answers:
            try:
                self._answers[doi] = await self._retracted(doi)
            except (httpx.HTTPError, ValidationError, TimeoutError):
                structlog.stdlib.get_logger().exception("the retraction lookup failed")
                return "unchecked"
        retracted = self._answers[doi]
        if retracted is None:
            return "not_applicable"
        return "retracted" if retracted else "not_retracted"

    async def _checked(
        self,
        claim: Claim,
        failures: list[ClaimFailure],
        snapshots: Mapping[str, Sequence[str]],
        logged: Mapping[int, Mapping[str, float]],
        slots: asyncio.Semaphore,
        judged: Mapping[str, list[ClaimFailure]],
    ) -> CheckedClaim:
        """claim with failures, the code checks', or else the support check's: the one
        judged holds for the same text, or one run once slots has room"""
        if failures:
            return {"claim": claim.text, "failures": failures}
        if claim.text in judged:
            return {"claim": claim.text, "failures": judged[claim.text]}
        try:
            async with slots:
                verdict = await self._check_support(
                    claim.text,
                    [
                        *(
                            f"[{citation.source_id}:{line}] "
                            f"{snapshots[citation.source_id][line - 1]}"
                            for citation in claim.citations
                            for line in range(citation.first, citation.last + 1)
                        ),
                        *(
                            f"{result.written} {result.metric} = "
                            f"{rendered(logged[result.run][result.metric])}"
                            for result in claim.results
                        ),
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
        """Checks the answer's claims and plan, with its source list, the list of
        failing claims the gate last put first in it and every UNVERIFIED and cited
        result's value the gate writes outside fenced code removed, sending the model
        back to fix the ones that fail, or to write again an answer that is empty or cut
        off or shorten one over the limits without checking it, while it has repairs
        left, else marking them unverified, listing them first, writing each cited
        result's value before its citation when it stands alone and each bidirectional
        control as its code point, or raising AnswerUnfinished for an answer still empty
        or cut off; leaves an answer code wrote as it is; logs the last round's code
        and support checks as feedback on the run's trace"""
        if state.get("answered_in_code"):
            return None
        if state.get("deep_research") and state.get("research_plan") is None:
            return None
        answer = state["messages"][-1]
        rounds = state.get("completion_gate", [])
        listed = next(
            (
                _failing(round_)
                for round_ in reversed(rounds)
                if round_["outcome"] == "unverified"
            ),
            [],
        )
        text = _unmarked(
            without_source_list(answer.text),
            _notice(listed, self._settings.max_answer_chars),
        )
        repairs = sum(round_["outcome"] == "sent_back" for round_ in rounds)
        if not text.strip() or answer.response_metadata.get(
            "normalized_finish_reason"
        ) not in ("stop", "tool_call"):
            if repairs >= self._settings.max_repairs:
                log_check(
                    "code_checks",
                    False,
                    "The answer is empty or was cut off before it ended normally",
                    None,
                )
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
                        "retractions": {},
                    },
                ],
                "messages": [HumanMessage(_unfinished_prompt())],
                "jump_to": "model",
            }
        reads = await self._reader.reads()
        snapshots = {read.snapshot_id: (read.text or "").split("\n") for read in reads}
        logged = await self._results()
        values = {
            run: {metric: rendered(value) for metric, value in metrics.items()}
            for run, metrics in logged.items()
        }
        plan = state.get("research_plan")
        marks = state.get("plan_marks", {})
        found = (
            [
                Claim(
                    text=text.strip(),
                    end=len(text.rstrip()),
                    citations=(),
                    results=(),
                    numbers=(),
                    stray_ids=(),
                    direction_controls=(),
                )
            ]
            if len(text) > self._settings.max_answer_chars
            else await asyncio.to_thread(claims, text)
        )
        too_long = (
            len(text) > self._settings.max_answer_chars
            or len(found) > self._settings.max_claims
        )
        cited = sorted(
            {
                citation.source_id
                for claim in [
                    *([] if too_long else found),
                    *(
                        claim
                        for mark in marks.values()
                        if mark["citation"] is not None
                        for claim in claims(mark["citation"])
                    ),
                ]
                for citation in claim.citations
                if citation.source_id in snapshots
            }
        )
        dois = {read.snapshot_id: read.doi for read in reads if read.doi is not None}
        retractions = dict(
            zip(
                cited,
                await asyncio.gather(
                    *(self._retraction(dois.get(source)) for source in cited)
                ),
                strict=True,
            )
        )
        uncovered = (
            []
            if plan is None
            else _plan_failures(
                plan,
                marks,
                snapshots,
                logged,
                self._settings.max_cited_lines,
                retractions,
            )
        )
        if (
            plan is not None
            and self._written is not None
            and plan["note"] not in await self._written()
        ):
            uncovered.append(
                {
                    "claim": f"The report is in the note {plan['note']}",
                    "failures": [
                        {
                            "check": "note_written",
                            "reason": f"The report isn't written into the plan's note: "
                            f"plan /wiki/{plan['note']} with plan_note at "
                            f"{plan['note']} and write its sections with "
                            "write_section",
                        }
                    ],
                }
            )
        if too_long:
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
            written: list[tuple[int, str]] = []
            if repairs < self._settings.max_repairs:
                return {
                    "completion_gate": [
                        *rounds,
                        {
                            "outcome": "sent_back",
                            "claims": [*checked, *uncovered],
                            "retractions": retractions,
                        },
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
            coded = await asyncio.to_thread(
                _code_checks,
                found,
                snapshots,
                logged,
                self._settings.max_cited_lines,
                retractions,
            )
            slots = asyncio.Semaphore(self._settings.max_concurrent_checks)
            checked = await asyncio.gather(
                *(
                    self._checked(claim, failures, snapshots, logged, slots, judged)
                    for claim, failures in zip(found, coded, strict=True)
                )
            )
            fixable = [
                claim
                for claim in [*checked, *uncovered]
                if any(
                    failure["check"]
                    not in (
                        "support_unchecked",
                        "retraction_unchecked",
                        "plan_answered",
                    )
                    for failure in claim["failures"]
                )
            ]
            if fixable and repairs < self._settings.max_repairs:
                return {
                    "completion_gate": [
                        *rounds,
                        {
                            "outcome": "sent_back",
                            "claims": [*checked, *uncovered],
                            "retractions": retractions,
                        },
                    ],
                    "messages": [
                        HumanMessage(
                            (
                                _deep_repair_prompt()
                                if state.get("deep_research")
                                else _repair_prompt()
                            ).substitute(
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
            written = await asyncio.to_thread(result_values, text, values)
        _log_checks(checked, None if too_long else self._settings.support_model)
        failing = [
            claim
            for claim, result in zip(found, checked, strict=True)
            if result["failures"]
        ]
        marked = await asyncio.to_thread(
            _shown,
            text,
            failing,
            [claim["claim"] for claim in uncovered],
            written,
            self._settings.max_answer_chars,
        )
        return {
            "completion_gate": [
                *rounds,
                {
                    "outcome": "unverified" if failing or uncovered else "passed",
                    "claims": [*checked, *uncovered],
                    "retractions": retractions,
                },
            ],
            **(
                {}
                if marked == answer.text
                else {"messages": [answer.model_copy(update={"content": marked})]}
            ),
        }
