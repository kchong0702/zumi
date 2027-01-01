from z0_guardrail.approval.enums import Asked, Mode, Risk

RUNS = {
    Mode.auto: {
        Risk.low: {Asked.exactly, Asked.follows},
        Risk.medium: {Asked.exactly, Asked.follows},
        Risk.high: {Asked.exactly},
    },
    Mode.always_approve: {
        Risk.low: set(Asked),
        Risk.medium: set(Asked),
        Risk.high: {Asked.exactly, Asked.follows},
    },
}
"""How clearly the user must have asked for an action of each risk for it to run
without asking them, in each mode the checker decides in"""


def runs(mode: Mode, risk: Risk, asked: Asked) -> bool:
    """Whether an action runs without asking the user in their mode"""
    return asked in RUNS[mode][risk]
