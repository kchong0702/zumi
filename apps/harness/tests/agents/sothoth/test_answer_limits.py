from collections.abc import Sequence
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from src.agents.sothoth.check_support import SupportVerdict
from src.agents.sothoth.completion_gate import CompletionGateMiddleware, GateRound
from src.core.config import CompletionGateSettings
from tests.agents.sothoth.test_unverified_notice import _NothingRead

FOUR = "Pods run. They share an IP. They restart. They stop."
LONG = f"Pods run {'and run ' * 12}until they stop."


async def _gated(
    answer: str, rounds: list[GateRound] | None = None
) -> tuple[dict[str, Any], list[str]]:
    """The update of a gate allowing 3 claims, 100 characters and one repair to a
    research call that read nothing and ended with answer, and each claim the support
    check was asked about"""
    asked: list[str] = []

    async def support(claim: str, lines: Sequence[str]) -> SupportVerdict:
        asked.append(claim)
        return SupportVerdict(reason="It states no fact.", verdict="not_a_claim")

    update = await CompletionGateMiddleware(
        _NothingRead(),
        support,
        CompletionGateSettings(max_claims=3, max_answer_chars=100, max_repairs=1),
    ).aafter_agent(
        {
            "messages": [AIMessage(answer)],
            "scope_id": "scope",
            "completion_gate": rounds or [],
        },
        Runtime(),
    )
    assert update
    return update, asked


async def test_an_answer_of_more_claims_than_the_limit_is_sent_back_unchecked():
    update, asked = await _gated(FOUR)

    told = update["messages"][0]
    assert isinstance(told, HumanMessage)
    assert "at most 3 sentences" in told.text
    assert update["jump_to"] == "model"
    assert [round_["outcome"] for round_ in update["completion_gate"]] == ["sent_back"]
    assert asked == []


async def test_an_answer_of_too_many_claims_after_its_repairs_is_all_unverified():
    sent_back, _ = await _gated(FOUR)

    update, asked = await _gated(FOUR, sent_back["completion_gate"])

    assert update["messages"][0].text == (
        "Couldn't verify: ` Pods run. `, ` They share an IP. `, ` They restart. `, "
        "` They stop. `\n\nPods run. [unverified] They share an IP. [unverified] "
        "They restart. [unverified] They stop. [unverified]"
    )
    assert update["completion_gate"][-1]["outcome"] == "unverified"
    assert asked == []


async def test_an_answer_longer_than_the_character_limit_is_sent_back_unchecked():
    update, asked = await _gated(LONG)

    told = update["messages"][0]
    assert isinstance(told, HumanMessage)
    assert "and at most 100 characters" in told.text
    assert update["jump_to"] == "model"
    assert [round_["outcome"] for round_ in update["completion_gate"]] == ["sent_back"]
    assert asked == []


async def test_an_answer_too_long_after_its_repairs_is_one_unverified_claim():
    sent_back, _ = await _gated(LONG)

    update, asked = await _gated(LONG, sent_back["completion_gate"])

    assert update["messages"][0].text == (
        f"Couldn't verify: ` {LONG} `\n\n{LONG} [unverified]"
    )
    assert update["completion_gate"][-1]["outcome"] == "unverified"
    assert asked == []


async def test_an_answer_at_both_limits_is_checked_claim_by_claim():
    answer = (
        "Pods run. They share an IP. "
        "They restart after a crash, as the kubelet sees fit, with a set backoff."
    )

    update, asked = await _gated(answer)

    assert len(answer) == 100
    assert asked == [
        "Pods run.",
        "They share an IP.",
        "They restart after a crash, as the kubelet sees fit, with a set backoff.",
    ]
    assert update["completion_gate"][-1]["outcome"] == "passed"
