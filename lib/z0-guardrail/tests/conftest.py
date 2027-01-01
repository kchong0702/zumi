from collections.abc import Sequence
from typing import Any, override

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from pydantic import Field

from z0_guardrail import Policy


class ScriptedModel(BaseChatModel):
    replies: list[AIMessage]
    requests: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    @override
    def _llm_type(self) -> str:
        return "scripted"

    @override
    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable:
        return self

    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.requests.append(messages)
        return ChatResult(
            generations=[ChatGeneration(message=self.replies[len(self.requests) - 1])]
        )


def judgement(
    risk: str, request_relation: str, reason: str = "It goes to Ali."
) -> AIMessage:
    """The checker's answer"""
    return calls(
        (
            "v",
            "Judgement",
            {"reason": reason, "risk": risk, "request_relation": request_relation},
        )
    )


def calls(*made: tuple[str, str, dict[str, Any]], text: str = "") -> AIMessage:
    """A model message that says text and calls each tool made names by id"""
    return AIMessage(
        text,
        tool_calls=[{"id": id, "name": name, "args": args} for id, name, args in made],
    )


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
