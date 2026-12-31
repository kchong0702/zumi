import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from string import Template
from typing import Literal, TypedDict

import httpx
import structlog
from anthropic import AnthropicError
from openai import OpenAIError

from src.agents.prompt import read_prompt
from src.agents.sothoth.checks.check_support import SupportVerdict
from src.core.config import CompletionGateSettings
from src.infrastructure import log_check
from src.infrastructure.experiments import rendered
from src.infrastructure.sources import (
    Claim,
    ResultCitation,
    SourceReader,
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

CitationCheck = Literal[
    "citation_format",
    "direction_control",
    "source_read",
    "quote_exists",
    "experiment_numbers",
    "older_snapshot",
    "researcher_lines",
    "supported",
    "support_unchecked",
]
"""A check of a claim; support_unchecked is the support check failing to run"""

CheckSupport = Callable[[str, Sequence[str]], Awaitable[SupportVerdict]]
"""Whether the source lines a claim cites support it"""

Results = Callable[[], Awaitable[Mapping[int, Mapping[str, float]]]]
"""The metrics each experiment run the run's research agent started logged, by
experiment run id"""

_SUPPORT_CHECKS: frozenset[CitationCheck] = frozenset(
    {"supported", "support_unchecked"}
)
"""The checks the support model makes; the others are code checks"""


def checks_prompt(max_cited_lines: int, support: bool) -> str:
    """What the model is told about the checks its answer and pages must pass, with
    the support check's when it is on"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/checks/citation_checks.md")
    ).substitute(
        max_cited_lines=max_cited_lines,
        support=f"{read_prompt(Path(__file__).parents[1] / 'prompts/checks/citation_checks_support.md')} "
        if support
        else "",
    )


def repair_prompt(deep: bool) -> Template:
    """What the model is told when it is sent back to fix failing claims, as deep
    research's lead when deep"""
    return Template(
        read_prompt(
            Path(__file__).parents[1]
            / "prompts/checks"
            / ("citation_repair_deep.md" if deep else "citation_repair.md")
        )
    )


class ClaimFailure(TypedDict):
    check: CitationCheck
    """The check the claim failed"""

    reason: str
    """Why, in words the research agent reads"""


class CheckedClaim(TypedDict):
    claim: str
    """The sentence or fenced code block, as the answer writes it"""

    failures: list[ClaimFailure]
    """The checks it failed, none when it passed"""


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
) -> list[ClaimFailure]:
    """Why claim fails the code checks, in order: each source id written as a
    citation naming at most max_lines lines, of a snapshot in snapshots, that has
    those lines, and each cited result's number matching what its run in logged
    logged; then no bidirectional control"""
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


def notice(failing: Sequence[str]) -> str:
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


def unmarked(answer: str) -> str:
    """answer without the UNVERIFIED the checks write, but in fenced code"""
    kept = ""
    end = 0
    for first, last in fenced(answer):
        kept += _WRITTEN.sub("", answer[end:first]) + answer[first:last]
        end = last
    return kept + _WRITTEN.sub("", answer[end:])


def _marks(text: str, failing: Sequence[Claim]) -> list[tuple[int, int, str]]:
    """Where UNVERIFIED goes after each failing claim of text but a fenced code block
    and one UNVERIFIED already follows"""
    blocks = fenced(text)
    return [
        (claim.end, claim.end, f" {UNVERIFIED}")
        for claim in failing
        if not any(first < claim.end <= last for first, last in blocks)
        and not text.startswith(f" {UNVERIFIED}", claim.end)
    ]


def marked(text: str, failing: Sequence[Claim]) -> str:
    """text with UNVERIFIED after each failing claim but a fenced code block, once, and
    each bidirectional control written as its code point, such as U+202E"""
    return _edited(text, [*_marks(text, failing), *controls(text)])


def marked_lines(page: str, failing: Sequence[Claim]) -> str:
    """page with UNVERIFIED after each failing claim, as marked has it, and each
    bidirectional control on those claims' lines written as its code point"""
    lines = [
        (
            page.rfind("\n", 0, claim.end) + 1,
            end if (end := page.find("\n", claim.end)) >= 0 else len(page),
        )
        for claim in failing
    ]
    return _edited(
        page,
        [
            *_marks(page, failing),
            *(
                control
                for control in controls(page)
                if any(first <= control[0] < last for first, last in lines)
            ),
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


def log_checks(checked: Sequence[CheckedClaim], support_model: str | None) -> None:
    """Logs whether every claim of checked passed the code checks, and, given the
    model that made them, the support checks, as feedback on the run's trace"""
    for name, support, model in (
        ("code_checks", False, None),
        *((("support_check", True, support_model),) if support_model else ()),
    ):
        failing = _failures_of(checked, support)
        log_check(name, not failing, failing or "Every claim passed", model)


class CitationChecker:
    def __init__(
        self,
        reader: SourceReader,
        check_support: CheckSupport | None,
        results: Results,
        settings: CompletionGateSettings,
    ) -> None:
        """Checks claims in code, with results for each cited experiment result, and
        then with check_support, when given"""
        self._reader = reader
        """Reads the run's snapshots from the ledger"""

        self._results = results
        """Reads the run's experiment results"""

        self._check_support = check_support
        """The support check, none when it is off"""

        self._settings = settings
        """How many lines a citation names and how many support checks run at once"""

        self._judged: dict[str, list[ClaimFailure]] = {}
        """What the support check found of each claim's text it checked"""

    async def _checked(
        self,
        claim: Claim,
        failures: list[ClaimFailure],
        snapshots: Mapping[str, Sequence[str]],
        logged: Mapping[int, Mapping[str, float]],
        slots: asyncio.Semaphore,
    ) -> CheckedClaim:
        """claim with failures, the code checks', or else the support check's, when it
        is on: the one it found for the same text, or one run once slots has room"""
        if failures or self._check_support is None:
            return {"claim": claim.text, "failures": failures}
        if claim.text in self._judged:
            return {"claim": claim.text, "failures": self._judged[claim.text]}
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
        self._judged[claim.text] = (
            [{"check": "supported", "reason": verdict.reason}]
            if verdict.verdict == "unsupported"
            else []
        )
        return {"claim": claim.text, "failures": self._judged[claim.text]}

    async def check(
        self, found: Sequence[Claim], older: Mapping[str, str]
    ) -> list[CheckedClaim]:
        """Each claim of found with why it fails: citing any of older, the older
        snapshots of the sources the run read by the id of the one it read, else the
        code checks, else the support check"""
        snapshots = await self._reader.snapshots()
        logged = await self._results()
        coded = await asyncio.to_thread(
            lambda: [
                [
                    {
                        "check": "older_snapshot",
                        "reason": f"{citation.source_id} is an older text of a "
                        f"source this run read as {older[citation.source_id]}: "
                        f"cite the lines of {older[citation.source_id]} that say "
                        "it, or remove the sentence",
                    }
                    for citation in claim.citations
                    if citation.source_id in older
                ]
                or code_failures(
                    claim, snapshots, logged, self._settings.max_cited_lines
                )
                for claim in found
            ]
        )
        slots = asyncio.Semaphore(self._settings.max_concurrent_checks)
        return await asyncio.gather(
            *(
                self._checked(claim, failures, snapshots, logged, slots)
                for claim, failures in zip(found, coded, strict=True)
            )
        )
