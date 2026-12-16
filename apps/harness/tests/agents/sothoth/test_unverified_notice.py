import asyncio
import gc
import time
from collections.abc import Sequence
from html.parser import HTMLParser
from itertools import pairwise
from typing import Any, override

import httpx
import pytest
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from markdown_it import MarkdownIt

from src.agents.sothoth.check_support import SupportVerdict
from src.agents.sothoth.completion_gate import (
    TOO_LONG,
    CompletionGateMiddleware,
    GateRound,
    Results,
)
from src.agents.sothoth.deep_research import ResearchPlan
from src.core.config import CompletionGateSettings
from src.infrastructure.persistence import SourceRead
from src.infrastructure.sources.reader import SourceReader

SOURCE = "src_0123456789ab"
TABLE = (
    "| Part | Job | Note |\n"
    "| --- | --- | --- |\n"
    f"| Pods [{SOURCE}:1] | run containers | yes |\n"
    f"| A \\| B | C | D [{SOURCE}:3] |"
)
PLAN: ResearchPlan = {"sub_questions": ["What does a pod run?"], "note": "pods.md"}


class _NothingRead(SourceReader):
    @override
    def __init__(self) -> None:
        """Stands in for the reader of a research call that read no source"""

    @override
    async def reads(self, scope_id: str) -> list[SourceRead]:
        return []


async def _no_record(doi: str) -> bool | None:
    """Stands in for Crossref holding no record of any DOI"""
    return None


async def _down(claim: str, lines: Sequence[str]) -> SupportVerdict:
    """Stands in for a support check that cannot run"""
    raise httpx.ConnectError("The gateway is down")


async def _no_results(scope_id: str) -> dict[int, dict[str, float]]:
    """Stands in for a research call that ran no experiment"""
    return {}


class _Codes(HTMLParser):
    @override
    def __init__(self) -> None:
        """Collects the text of each code element in HTML with the tags it is in"""
        super().__init__()
        self.codes: list[tuple[list[str], str]] = []
        self._open: list[str] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._open.append(tag)
        if tag == "code":
            self.codes.append((self._open[:-1], ""))

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag in self._open:
            del self._open[len(self._open) - self._open[::-1].index(tag) - 1 :]

    @override
    def handle_data(self, data: str) -> None:
        if self._open[-1:] == ["code"]:
            within, text = self.codes[-1]
            self.codes[-1] = (within, text + data)


async def _nothing_written() -> frozenset[str]:
    """Stands in for a run that wrote no file in its wiki"""
    return frozenset()


async def _accuracy(scope_id: str) -> dict[int, dict[str, float]]:
    """Stands in for a research call whose run 1 logged an accuracy of 0.9"""
    return {1: {"accuracy": 0.9}}


async def _gated(
    answer: str,
    rounds: list[GateRound] | None = None,
    plan: ResearchPlan | None = None,
    results: Results = _no_results,
) -> dict[str, Any]:
    """The gate's update to the state of a research call that read nothing, logged
    results, marked no sub-question of plan, wrote no file, had the gate's rounds and
    ended with answer, with no support check and no repairs"""
    update = await CompletionGateMiddleware(
        _NothingRead(),
        _down,
        _no_record,
        results,
        CompletionGateSettings(max_repairs=0),
        _nothing_written,
    ).aafter_agent(
        {
            "messages": [
                AIMessage(
                    answer, response_metadata={"normalized_finish_reason": "stop"}
                )
            ],
            "scope_id": "scope",
            "completion_gate": rounds or [],
            **(
                {}
                if plan is None
                else {"deep_research": True, "research_plan": plan, "plan_marks": {}}
            ),
        },
        Runtime(),
    )
    assert update
    return update


@pytest.mark.parametrize(
    "answer",
    [
        TABLE,
        "| Part | Note |\n| --- | --- |\n"
        + "\n".join(f"| Pod {row} | runs [{SOURCE}:{row}] |" for row in range(1, 101)),
        f"~~Pods run containers [{SOURCE}:1]. They share an IP [{SOURCE}:2].~~ Done.",
        f"<del>Pods run containers [{SOURCE}:1].</del> They share an IP.",
        f"- Start one [{SOURCE}:1].\n  ```sh\n  kubectl run\n- Then check it [{SOURCE}:2].",
        f"Start one [{SOURCE}:1].\n\n<!--\nRun it [{SOURCE}:2].",
        f"Start one [{SOURCE}:1].\n\n<pre>\nRun it [{SOURCE}:2].",
        f"Run ``kubectl `run` `` to start one [{SOURCE}:1].",
        f"`kubectl run` starts one.\n\n```sh\nkubectl run\n```\n[{SOURCE}:1]",
        f"Pods run\ncontainers [{SOURCE}:1].",
    ],
)
async def test_every_claim_that_failed_is_listed_as_code_in_the_answers_first_paragraph(
    answer: str,
):
    update = await _gated(answer)
    shown = _Codes()
    shown.feed(MarkdownIt("gfm-like2").render(update["messages"][0].text))

    failed = [
        " ".join(claim["claim"].splitlines())
        for claim in update["completion_gate"][-1]["claims"]
        if claim["failures"]
    ]
    assert failed
    assert [text for within, text in shown.codes[: len(failed)]] == failed
    assert all(within == ["p"] for within, _ in shown.codes[: len(failed)])


@pytest.mark.parametrize(
    "answer",
    [TABLE, "Pods run.\n\n```py\nx = 1", "Pods run.\n\n```py\nx = 1\n```\n\nDone."],
)
async def test_an_answer_the_gate_showed_is_left_as_it_is_when_checked_again(
    answer: str,
):
    shown = await _gated(answer)

    assert "messages" not in await _gated(
        shown["messages"][0].text, shown["completion_gate"]
    )


async def test_a_report_the_gate_showed_with_its_plan_undone_is_left_as_it_is_when_checked_again():
    shown = await _gated(TABLE, plan=PLAN)

    assert "messages" not in await _gated(
        shown["messages"][0].text, shown["completion_gate"], PLAN
    )


async def test_a_report_too_long_to_check_still_lists_its_undone_plan_parts():
    report = "Pods run. " * 5000

    shown = await _gated(report, plan=PLAN)

    assert shown["messages"][0].text == (
        f"{TOO_LONG}\n\nCouldn't verify: ` Sub-question 1: What does a pod run? `, "
        f"` The report is in the note pods.md `\n\n{report.rstrip()} [unverified] "
    )
    assert "messages" not in await _gated(
        shown["messages"][0].text, shown["completion_gate"], PLAN
    )


async def test_an_answer_the_gate_showed_with_values_and_controls_is_checked_bare():
    shown = await _gated(
        "Pods run\u202e. Accuracy was [run_1:accuracy].", results=_accuracy
    )

    assert shown["messages"][0].text == (
        "Couldn't verify: ` Pods runU+202E. `, ` Accuracy was [run_1:accuracy]. `\n\n"
        "Pods runU+202E. [unverified] Accuracy was \u20660.9\u2069 [run_1:accuracy]. "
        "[unverified]"
    )
    assert "messages" not in await _gated(
        shown["messages"][0].text, shown["completion_gate"], results=_accuracy
    )


async def test_an_answer_that_only_looks_like_the_gates_list_is_checked_whole():
    update = await _gated("Couldn't verify: x")

    assert update["messages"][0].text == (
        "Couldn't verify: ` Couldn't verify: x `\n\nCouldn't verify: x [unverified]"
    )


@pytest.mark.parametrize(
    "answer",
    [
        "Pods run, " * 3000,
        "x" * 30000,
        "`" * 6000,
        "[src_" * 6000,
        "Pods run." + " \t" * 50000,
    ],
)
async def test_other_tasks_keep_running_while_the_gate_splits_a_long_answer(
    answer: str,
):
    ticks = [time.monotonic()]

    async def tick() -> None:
        while True:
            ticks.append(time.monotonic())
            await asyncio.sleep(0.005)

    ticking = asyncio.create_task(tick())
    gc.disable()
    try:
        await _gated(answer)
    finally:
        gc.enable()
    ticks.append(time.monotonic())
    ticking.cancel()

    assert max(later - earlier for earlier, later in pairwise(ticks)) < 0.1


async def _many(scope_id: str) -> dict[int, dict[str, float]]:
    """Stands in for a research call whose run 1 logged 200 metrics, 0 to 199"""
    return {1: {f"m{index}": float(index) for index in range(200)}}


async def test_other_tasks_keep_running_while_the_gate_checks_typed_numbers():
    answer = f"Pods ran {' '.join(str(number) for number in range(1000, 3000))}."
    ticks = [time.monotonic()]

    async def tick() -> None:
        while True:
            ticks.append(time.monotonic())
            await asyncio.sleep(0.005)

    ticking = asyncio.create_task(tick())
    gc.disable()
    try:
        await _gated(answer, results=_many)
    finally:
        gc.enable()
    ticks.append(time.monotonic())
    ticking.cancel()

    assert max(later - earlier for earlier, later in pairwise(ticks)) < 0.1
