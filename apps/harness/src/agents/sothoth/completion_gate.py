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

from src.agents.prompt import read_prompt
from src.agents.sothoth.check_support import SupportVerdict
from src.agents.sothoth.errors import AnswerUnfinished
from src.agents.sothoth.sources_middleware import SourcesState
from src.agents.sothoth.untrusted import untrusted
from src.core.config import CompletionGateSettings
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
that failed it, listing each of them"""

TOO_LONG = "This answer was too long to check; none of it is verified."
"""The paragraph the gate puts first in an answer it shows with more characters than
it checks, in place of listing the whole answer"""

_WRITTEN = re.compile(
    rf"(?<![ \t])[ \t]*{re.escape(UNVERIFIED)}|\u2066-?(?:[0-9]+(?:\.[0-9]+)?"
    r"(?:e[-+][0-9]+)?|nan|inf)\u2069 (?=\[run_[0-9]+:)"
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
]
"""A check of the gate; answer_unfinished is the answer being empty or cut off, with
no normalized_finish_reason or one but stop or tool_call, answer_length is it holding
more claims or characters than the gate checks, and support_unchecked is the support
check failing to run"""

CheckSupport = Callable[[str, Sequence[str]], Awaitable[SupportVerdict]]
"""Whether the source lines a claim cites support it"""

Results = Callable[[str], Awaitable[Mapping[int, Mapping[str, float]]]]
"""The metrics each experiment run of a research call logged, by run id"""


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


class GateState(SourcesState):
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


def _code_failures(
    claim: Claim,
    snapshots: Mapping[str, Sequence[str]],
    logged: Mapping[int, Mapping[str, float]],
    by_value: Mapping[Decimal, Sequence[str]],
    max_lines: int,
) -> list[ClaimFailure]:
    """Why claim fails the code checks: each source id written as a citation naming
    at most max_lines lines, of a snapshot in snapshots, that has those lines, no
    bidirectional control, and experiment honesty against the results in logged,
    by_value giving the results that logged each value"""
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
) -> list[list[ClaimFailure]]:
    """Why each claim of found fails the code checks, finding once the results in
    logged that logged each value, sign aside, as the log or the user writes it"""
    by_value: defaultdict[Decimal, list[str]] = defaultdict(list)
    for run, metrics in logged.items():
        for metric, value in metrics.items():
            for written in {
                Decimal(repr(value)).copy_abs(),
                Decimal(rendered(value)).copy_abs(),
            }:
                by_value[written].append(f"[run_{run}:{metric}]")
    return [
        _code_failures(claim, snapshots, logged, by_value, max_lines) for claim in found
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


def _notice(failing: Sequence[str], max_chars: int) -> str:
    """A first paragraph starting with NOTICE that lists each claim of failing as
    inline code on one line with each bidirectional control written as its code
    point, TOO_LONG when one has more than max_chars characters, none when failing is
    empty"""
    if not failing:
        return ""
    if any(len(claim) > max_chars for claim in failing):
        return f"{TOO_LONG}\n\n"
    codes: list[str] = []
    for claim in failing:
        line = " ".join(claim.splitlines())
        line = _edited(line, controls(line))
        fence = "`" * (max(map(len, re.findall("`+", line)), default=0) + 1)
        codes.append(f"{fence} {line} {fence}")
    return f"{NOTICE} {', '.join(codes)}\n\n"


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
    values: Sequence[tuple[int, str]],
    max_chars: int,
) -> str:
    """answer with each value in values written before the result citation at its
    position, UNVERIFIED after each failing claim but a fenced code block and each
    bidirectional control written as its code point, such as U+202E, so none reorders
    the answer, and when any fails, a first paragraph listing each one as inline code
    on one line, or TOO_LONG when one has more than max_chars characters"""
    blocks = fenced(answer)
    return _notice([claim.text for claim in failing], max_chars) + _edited(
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


class CompletionGateMiddleware(AgentMiddleware[GateState]):
    state_schema = GateState

    def __init__(
        self,
        reader: SourceReader,
        check_support: CheckSupport,
        results: Results,
        settings: CompletionGateSettings,
    ) -> None:
        """Checks each claim of the agent's answer when it ends, in code and then with
        check_support, sends the agent back to fix the claims that fail, marks the
        ones that still fail unverified and writes each cited result's value"""
        super().__init__()
        self._reader = reader
        """Reads the research call's snapshots from the ledger"""

        self._results = results
        """Reads the research call's experiment results"""

        self._check_support = check_support
        """The support check"""

        self._settings = settings
        """How many lines a citation names, how often the agent is sent back, how
        many support checks run at once and how long an answer may be to be checked"""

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
        """Checks the answer's claims, with the list of failing claims the gate last
        put first in it and every UNVERIFIED and cited result's value the gate writes
        outside fenced code removed, sending the model back to fix the ones that fail,
        or to write again an answer that is empty or cut off or shorten one over the
        limits without checking it, while it has repairs left, else marking them
        unverified, listing them first, writing each cited result's value before its
        citation when it stands alone and each bidirectional control as its code point,
        or raising AnswerUnfinished for an answer still empty or cut off"""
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
            written: list[tuple[int, str]] = []
            if repairs < self._settings.max_repairs:
                return {
                    "completion_gate": [
                        *rounds,
                        {"outcome": "sent_back", "claims": checked},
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
            snapshots = await self._reader.snapshots(state["scope_id"])
            logged = await self._results(state["scope_id"])
            values = {
                run: {metric: rendered(value) for metric, value in metrics.items()}
                for run, metrics in logged.items()
            }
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
                    failure["check"] != "support_unchecked"
                    for failure in claim["failures"]
                )
            ]
            if fixable and repairs < self._settings.max_repairs:
                return {
                    "completion_gate": [
                        *rounds,
                        {"outcome": "sent_back", "claims": list(checked)},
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
            written = await asyncio.to_thread(result_values, text, values)
        failing = [
            claim
            for claim, result in zip(found, checked, strict=True)
            if result["failures"]
        ]
        marked = await asyncio.to_thread(
            _shown, text, failing, written, self._settings.max_answer_chars
        )
        return {
            "completion_gate": [
                *rounds,
                {
                    "outcome": "unverified" if failing else "passed",
                    "claims": list(checked),
                },
            ],
            **(
                {}
                if marked == answer.text
                else {"messages": [answer.model_copy(update={"content": marked})]}
            ),
        }
