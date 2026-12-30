import pytest

from x0_guardrail import Asked, Risk, runs


@pytest.mark.parametrize(
    ("risk", "asked", "run"),
    [
        (Risk.low, Asked.exactly, True),
        (Risk.low, Asked.follows, True),
        (Risk.low, Asked.no, False),
        (Risk.medium, Asked.exactly, True),
        (Risk.medium, Asked.follows, True),
        (Risk.medium, Asked.no, False),
        (Risk.high, Asked.exactly, True),
        (Risk.high, Asked.follows, False),
        (Risk.high, Asked.no, False),
    ],
)
def test_an_action_runs_only_when_asked_for_clearly_enough(
    risk: Risk, asked: Asked, run: bool
):
    assert runs(risk, asked) is run
