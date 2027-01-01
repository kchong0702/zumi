import pytest

from z0_guardrail import Asked, Mode, Risk, runs


@pytest.mark.parametrize(
    ("mode", "risk", "asked", "run"),
    [
        (Mode.auto, Risk.low, Asked.exactly, True),
        (Mode.auto, Risk.low, Asked.follows, True),
        (Mode.auto, Risk.low, Asked.no, False),
        (Mode.auto, Risk.medium, Asked.exactly, True),
        (Mode.auto, Risk.medium, Asked.follows, True),
        (Mode.auto, Risk.medium, Asked.no, False),
        (Mode.auto, Risk.high, Asked.exactly, True),
        (Mode.auto, Risk.high, Asked.follows, False),
        (Mode.auto, Risk.high, Asked.no, False),
        (Mode.always_approve, Risk.low, Asked.no, True),
        (Mode.always_approve, Risk.medium, Asked.no, True),
        (Mode.always_approve, Risk.high, Asked.exactly, True),
        (Mode.always_approve, Risk.high, Asked.follows, True),
        (Mode.always_approve, Risk.high, Asked.no, False),
    ],
)
def test_an_action_runs_only_when_asked_for_clearly_enough_for_the_mode(
    mode: Mode, risk: Risk, asked: Asked, run: bool
):
    assert runs(mode, risk, asked) is run
