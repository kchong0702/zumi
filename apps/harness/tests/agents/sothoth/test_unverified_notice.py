import asyncio
import gc
import time
from collections.abc import Sequence
from html.parser import HTMLParser
from itertools import pairwise
from typing import override

import httpx
import pytest
from markdown_it import MarkdownIt

from src.agents.sothoth.checks.check_support import SupportVerdict
from src.agents.sothoth.checks.citation_checker import (
    CitationChecker,
    Results,
    marked,
    notice,
    unmarked,
)
from src.core.config import CompletionGateSettings
from src.features.sources.schemas import SourceRead
from src.infrastructure.sources import claims
from src.infrastructure.sources.reader import SourceReader

SOURCE = "src_0123456789ab"
TABLE = (
    "| Part | Job | Note |\n"
    "| --- | --- | --- |\n"
    f"| Pods [{SOURCE}:1] | run containers | yes |\n"
    f"| A \\| B | C | D [{SOURCE}:3] |"
)


class _NothingRead(SourceReader):
    @override
    def __init__(self) -> None:
        """Stands in for the reader of a research call that read no source"""

    @override
    async def reads(self) -> list[SourceRead]:
        return []


async def _down(claim: str, lines: Sequence[str]) -> SupportVerdict:
    """Stands in for a support check that cannot run"""
    raise httpx.ConnectError("The gateway is down")


async def _no_results() -> dict[int, dict[str, float]]:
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


async def _accuracy() -> dict[int, dict[str, float]]:
    """Stands in for a research call whose run 1 logged an accuracy of 0.9"""
    return {1: {"accuracy": 0.9}}


async def _gated(answer: str, results: Results = _no_results) -> tuple[str, list[str]]:
    """The answer the user sees when a research call that read nothing and logged
    results ended with answer, with the support check down and no repairs left, and the
    claims that failed"""
    text = unmarked(answer)
    found = await asyncio.to_thread(claims, text)
    checked = await CitationChecker(
        _NothingRead(), _down, results, CompletionGateSettings(max_repairs=0)
    ).check(found, {})
    failing = [
        claim
        for claim, result in zip(found, checked, strict=True)
        if result["failures"]
    ]
    shown = await asyncio.to_thread(
        lambda: notice([claim.text for claim in failing]) + marked(text, failing)
    )
    return shown, [claim.text for claim in failing]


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
    text, failing = await _gated(answer)
    shown = _Codes()
    shown.feed(MarkdownIt("gfm-like2").render(text))

    failed = [" ".join(claim.splitlines()) for claim in failing]
    assert failed
    assert [text for within, text in shown.codes[: len(failed)]] == failed
    assert all(within == ["p"] for within, _ in shown.codes[: len(failed)])


async def test_an_answer_with_controls_shows_each_as_its_code_point():
    shown, _ = await _gated(
        "Pods run\u202e. Accuracy was [run_1:accuracy].", results=_accuracy
    )

    assert shown == (
        "Couldn't verify: ` Pods runU+202E. `, ` Accuracy was [run_1:accuracy]. `\n\n"
        "Pods runU+202E. [unverified] Accuracy was [run_1:accuracy]. [unverified]"
    )


async def test_an_answer_that_only_looks_like_the_list_of_failing_claims_is_checked_whole():
    shown, _ = await _gated("Couldn't verify: x")

    assert shown == (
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
async def test_other_tasks_keep_running_while_the_checks_split_a_long_answer(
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
