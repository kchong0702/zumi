import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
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
from src.agents.sothoth.middlewares.deep_research import DeepResearchState
from src.agents.sothoth.middlewares.sources_middleware import (
    SourcesState,
    without_source_list,
)
from src.core.config import CompletionGateSettings
from src.infrastructure import log_check
from src.infrastructure.experiments import rendered
from src.infrastructure.sources import (
    Claim,
    ResultCitation,
    SourceReader,
    claims,
    controls,
    fenced,
)

UNVERIFIED = "[unverified]"
"""What follows each claim of the answer the user sees that failed the gate, but a
fenced code block"""

NOTICE = "Couldn't verify:"
"""What starts the paragraph the gate puts first in an answer it shows with claims
that failed it, listing each of them"""

_WRITTEN = re.compile(rf"(?<![ \t])[ \t]*{re.escape(UNVERIFIED)}")
"""What the gate writes in an answer: UNVERIFIED, with the spaces and tabs before it,
matched only from the first of them, so a long run of them is read once"""

GateCheck = Literal[
    "citation_format",
    "direction_control",
    "source_read",
    "quote_exists",
    "experiment_numbers",
    "supported",
    "support_unchecked",
    "not_retracted",
    "retraction_unchecked",
]
"""A check of the gate; support_unchecked is the support check failing to run,
not_retracted checks that Crossref records no cited DOI retracted and
retraction_unchecked is Crossref failing to answer"""

Retraction = Literal["retracted", "not_retracted", "not_applicable", "unchecked"]
"""What Crossref says of a cited source's DOI: not_applicable for a source with no
DOI or one Crossref holds no record of, unchecked when Crossref failed to answer"""

CheckSupport = Callable[[str, Sequence[str]], Awaitable[SupportVerdict]]
"""Whether the source lines a claim cites support it"""

Retracted = Callable[[str], Awaitable[bool | None]]
"""Whether Crossref records a DOI retracted, none when it holds no record of it"""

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
def _support_prompt() -> str:
    """What the model is told about the support check"""
    return read_prompt(
        Path(__file__).parents[1] / "prompts/checks/completion_gate_support.md"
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


def _matches(written: str, logged: float) -> bool:
    """Whether written, a number or a percent, is logged rounded to the decimals
    written"""
    try:
        number = Decimal(written.removesuffix("%").strip().replace("\u2212", "-"))
    except InvalidOperation:
        return False
    value = Decimal(rendered(logged)) * (100 if written.endswith("%") else 1)
    return value.quantize(number, ROUND_HALF_UP) == number


def _number_failure(
    result: ResultCitation, logged: Mapping[int, Mapping[str, float]]
) -> ClaimFailure | None:
    """Why the number written before result fails: its run isn't one of logged, the
    run logged no such metric, no number is written right before it, or the number
    isn't the logged value rounded to its decimals or as a percent"""
    metrics = logged.get(result.run)
    if metrics is None:
        reason = f"run_{result.run} isn't a run of run_experiment in this turn"
    elif result.metric not in metrics:
        reason = f"run_{result.run} logged no {result.metric}: it logged " + (
            ", ".join(metrics) or "no metrics"
        )
    elif result.value is None:
        reason = (
            f"write the number {result.written} cites right before it, as in "
            f"{rendered(metrics[result.metric])} {result.written}"
        )
    elif not _matches(result.value, metrics[result.metric]):
        reason = (
            f"{result.value} isn't what run_{result.run} logged, "
            f"{result.metric} = {rendered(metrics[result.metric])}: write it rounded "
            "to the decimals you show, or as a percent"
        )
    else:
        return None
    return {"check": "experiment_numbers", "reason": reason}


def code_failures(
    claim: Claim,
    snapshots: Mapping[str, Sequence[str]],
    logged: Mapping[int, Mapping[str, float]],
    max_lines: int,
    retractions: Mapping[str, Retraction],
) -> list[ClaimFailure]:
    """Why claim fails the code checks, in order: each source id written as a
    citation naming at most max_lines lines, of a snapshot in snapshots, that has
    those lines, each cited result's number matching what its run in logged logged,
    and retractions saying no cited source is retracted or went unchecked; then no
    bidirectional control"""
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
    failures.extend(
        failure
        for result in claim.results
        if (failure := _number_failure(result, logged)) is not None
    )
    for source_id in dict.fromkeys(citation.source_id for citation in claim.citations):
        if retractions.get(source_id) == "retracted":
            failures.append(
                {
                    "check": "not_retracted",
                    "reason": f"{source_id} is retracted, as Crossref records for "
                    "its DOI",
                }
            )
        elif retractions.get(source_id) == "unchecked":
            failures.append(
                {
                    "check": "retraction_unchecked",
                    "reason": f"Crossref couldn't be asked whether {source_id} is "
                    "retracted",
                }
            )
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
    return failures


def _edited(text: str, edits: Sequence[tuple[int, int, str]]) -> str:
    """text with each part edits names by where it starts and ends replaced by the
    text edits gives it"""
    parts: list[str] = []
    at = 0
    for start, end, added in sorted(edits):
        parts += [text[at:start], added]
        at = end
    return "".join([*parts, text[at:]])


def _notice(failing: Sequence[str]) -> str:
    """A first paragraph starting with NOTICE that lists each claim of failing as
    inline code on one line with each bidirectional control written as its code point,
    none when there is none"""
    codes: list[str] = []
    for claim in failing:
        line = " ".join(claim.splitlines())
        line = _edited(line, controls(line))
        fence = "`" * (max(map(len, re.findall("`+", line)), default=0) + 1)
        codes.append(f"{fence} {line} {fence}")
    return f"{NOTICE} {', '.join(codes)}\n\n" if codes else ""


def _failing(round_: GateRound) -> list[str]:
    """Each claim round_ checked that failed"""
    return [claim["claim"] for claim in round_["claims"] if claim["failures"]]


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


def _shown(answer: str, failing: Sequence[Claim]) -> str:
    """answer with UNVERIFIED after each failing claim but a fenced code block and each
    bidirectional control written as its code point, such as U+202E, so none reorders
    the answer, and when any fails, a first paragraph listing each as inline code on
    one line"""
    blocks = fenced(answer)
    return _notice([claim.text for claim in failing]) + _edited(
        answer,
        [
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
        check_support: CheckSupport | None,
        retracted: Retracted,
        results: Results,
        settings: CompletionGateSettings,
    ) -> None:
        """Checks each claim of the agent's answer when it ends, in code, with
        retracted for each cited DOI and results for each cited experiment result, and
        then with check_support, when given, sends the agent back to fix what fails and
        marks what still fails unverified"""
        super().__init__()
        self._reader = reader
        """Reads the run's snapshots from the ledger"""

        self._results = results
        """Reads the run's experiment results"""

        self._check_support = check_support
        """The support check, none when it is off"""

        self._retracted = retracted
        """Asks Crossref whether a DOI is retracted"""

        self._settings = settings
        """How many lines a citation names, how often the agent is sent back and how
        many support checks run at once"""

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
            support="" if self._check_support is None else f"{_support_prompt()} ",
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
        """claim with failures, the code checks', or else the support check's, when it
        is on: the one judged holds for the same text, or one run once slots has room"""
        if failures or self._check_support is None:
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
        """Checks the answer's claims, with its source list, the list of failing
        claims the gate last put first in it and every UNVERIFIED the gate writes
        outside fenced code removed, sending the model back to fix the ones that fail
        while it has repairs left, else marking them unverified, listing them first and
        writing each bidirectional control as its code point; leaves an answer code
        wrote as it is; logs the last round's code and support checks as feedback on
        the run's trace"""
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
        text = _unmarked(without_source_list(answer.text), _notice(listed))
        repairs = sum(round_["outcome"] == "sent_back" for round_ in rounds)
        reads = await self._reader.reads()
        snapshots = {read.snapshot_id: (read.text or "").split("\n") for read in reads}
        logged = await self._results()
        found = await asyncio.to_thread(claims, text)
        cited = sorted(
            {
                citation.source_id
                for claim in found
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
        judged = {
            claim["claim"]: claim["failures"]
            for round_ in rounds
            for claim in round_["claims"]
            if all(failure["check"] == "supported" for failure in claim["failures"])
        }
        coded = await asyncio.to_thread(
            lambda: [
                code_failures(
                    claim,
                    snapshots,
                    logged,
                    self._settings.max_cited_lines,
                    retractions,
                )
                for claim in found
            ]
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
            for claim in checked
            if any(
                failure["check"] not in ("support_unchecked", "retraction_unchecked")
                for failure in claim["failures"]
            )
        ]
        if fixable and repairs < self._settings.max_repairs:
            return {
                "completion_gate": [
                    *rounds,
                    {
                        "outcome": "sent_back",
                        "claims": checked,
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
        _log_checks(
            checked,
            None if self._check_support is None else self._settings.support_model,
        )
        failing = [
            claim
            for claim, result in zip(found, checked, strict=True)
            if result["failures"]
        ]
        marked = await asyncio.to_thread(_shown, text, failing)
        return {
            "completion_gate": [
                *rounds,
                {
                    "outcome": "unverified" if failing else "passed",
                    "claims": checked,
                    "retractions": retractions,
                },
            ],
            **(
                {}
                if marked == answer.text
                else {"messages": [answer.model_copy(update={"content": marked})]}
            ),
        }
