from z0_guardrail.approval.enums import Asked, Risk

RUNS = {
    Risk.low: {Asked.exactly, Asked.follows},
    Risk.medium: {Asked.exactly, Asked.follows},
    Risk.high: {Asked.exactly},
}
"""How clearly the user must have asked for an action of each risk for it to run
without asking them"""


def runs(risk: Risk, asked: Asked) -> bool:
    """Whether an action runs without asking the user"""
    return asked in RUNS[risk]
