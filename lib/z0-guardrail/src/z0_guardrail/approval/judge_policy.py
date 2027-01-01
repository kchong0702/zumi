from z0_guardrail.approval.enums import Mode, RequestRelation, Risk

RISK_LEVEL = {
    Mode.AUTO: {
        Risk.LOW: {RequestRelation.EXPLICIT, RequestRelation.IMPLIED},
        Risk.MEDIUM: {RequestRelation.EXPLICIT, RequestRelation.IMPLIED},
        Risk.HIGH: {RequestRelation.EXPLICIT},
    },
    Mode.ALWAYS_APPROVE: {
        Risk.LOW: set(RequestRelation),
        Risk.MEDIUM: set(RequestRelation),
        Risk.HIGH: {RequestRelation.EXPLICIT, RequestRelation.IMPLIED},
    },
}
"""How clearly the user must have asked for an action of each risk for it to run
without asking them, in each mode the checker decides in"""


def judge_assess(mode: Mode, risk: Risk, request_relation: RequestRelation) -> bool:
    """Whether an action runs without asking the user in their mode"""
    return request_relation in RISK_LEVEL[mode][risk]
