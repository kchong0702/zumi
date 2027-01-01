from dataclasses import dataclass, field
from typing import override

import pytest
from pydantic import BaseModel

from z0_guardrail import CheckerModel, Policy


@dataclass
class ScriptedModel(CheckerModel):
    answers: list[object]
    asked: list[tuple[str, str]] = field(default_factory=list)

    @override
    async def answer(
        self, instructions: str, question: str, schema: type[BaseModel]
    ) -> object:
        self.asked.append((instructions, question))
        return self.answers[len(self.asked) - 1]


def judgement(
    risk: str, request_relation: str, reason: str = "It goes to Ali."
) -> object:
    """The checker's answer"""
    return {"reason": reason, "risk": risk, "request_relation": request_relation}


@pytest.fixture
def policy() -> Policy:
    """A mail assistant's policy"""
    return Policy(
        about="A mail assistant.",
        always_ask=frozenset({"delete"}),
        risky=("Sending a password",),
        fine=("Saving a draft",),
        asks_for_user=frozenset({"schedule"}),
    )
