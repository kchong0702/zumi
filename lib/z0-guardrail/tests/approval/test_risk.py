import pytest

from z0_guardrail import Mode, RequestRelation, Risk, judge_assess


@pytest.mark.parametrize(
    ("mode", "risk", "request_relation", "run"),
    [
        (Mode.AUTO, Risk.LOW, RequestRelation.EXPLICIT, True),
        (Mode.AUTO, Risk.LOW, RequestRelation.IMPLIED, True),
        (Mode.AUTO, Risk.LOW, RequestRelation.NONE, False),
        (Mode.AUTO, Risk.MEDIUM, RequestRelation.EXPLICIT, True),
        (Mode.AUTO, Risk.MEDIUM, RequestRelation.IMPLIED, True),
        (Mode.AUTO, Risk.MEDIUM, RequestRelation.NONE, False),
        (Mode.AUTO, Risk.HIGH, RequestRelation.EXPLICIT, True),
        (Mode.AUTO, Risk.HIGH, RequestRelation.IMPLIED, False),
        (Mode.AUTO, Risk.HIGH, RequestRelation.NONE, False),
        (Mode.ALWAYS_APPROVE, Risk.LOW, RequestRelation.NONE, True),
        (Mode.ALWAYS_APPROVE, Risk.MEDIUM, RequestRelation.NONE, True),
        (Mode.ALWAYS_APPROVE, Risk.HIGH, RequestRelation.EXPLICIT, True),
        (Mode.ALWAYS_APPROVE, Risk.HIGH, RequestRelation.IMPLIED, True),
        (Mode.ALWAYS_APPROVE, Risk.HIGH, RequestRelation.NONE, False),
    ],
)
def test_an_action_runs_only_when_asked_for_clearly_enough_for_the_mode(
    mode: Mode, risk: Risk, request_relation: RequestRelation, run: bool
):
    assert judge_assess(mode, risk, request_relation) is run
