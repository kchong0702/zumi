from collections.abc import Mapping
from functools import cache
from pathlib import Path
from string import Template
from typing import override

from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.decisions import (
    BaseDecisionModel,
    Choice,
    ChoiceAnswer,
    ClassifierResponse,
    Question,
    State,
)
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel, ConfigDict
from z0_guardrail import HELPER_TRUST, Origin

from src.agents.prompt import read_prompt
from src.core.config import Provider


class LabelPick(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    label: str
    """The label of the one choice that fits the message best"""


@cache
def _pick_prompt() -> Template:
    """What the chat model is asked to pick a label with"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/chat_model_classifier.md")
    )


def _choices(questions: Mapping[str, Question]) -> dict[str, Choice]:
    """questions, refused unless each is a Choice"""
    choices = {
        name: question
        for name, question in questions.items()
        if isinstance(question, Choice)
    }
    if len(choices) != len(questions):
        raise ValueError("a chat model classifier answers only Choice questions")
    return choices


def _asked(state: State, question: Choice) -> list[HumanMessage]:
    """The message that asks for the label of question that fits state"""
    return [
        HumanMessage(
            _pick_prompt().substitute(
                instructions=question.instructions,
                choices="\n".join(
                    f"- {label}: {criteria}"
                    for label, criteria in question.criteria.items()
                ),
                message=HELPER_TRUST.wrap_untrusted(
                    "message",
                    state.text if isinstance(state, BaseMessage) else str(state),
                    Origin.USER,
                ),
            )
        )
    ]


def _answer(question: Choice, picked: dict | BaseModel) -> ChoiceAnswer:
    """The answer of the label picked for question, refused when question has no such
    label"""
    label = LabelPick.model_validate(picked).label
    if label not in question.criteria:
        raise ValueError(f"the classifier picked {label}, which is not a label")
    return ChoiceAnswer(
        type="choice",
        choice=label,
        probabilities={other: float(other == label) for other in question.criteria},
        confidence=1.0,
    )


class ChatModelClassifier(BaseDecisionModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str | None = None
    """Name its runs are traced under, its class name when none"""

    model: str
    """Exact model the chat model is, such as glm-5.3"""

    provider: Provider
    """Where the chat model's calls go"""

    chat_model: BaseChatModel
    """Picks the label of each question"""

    @property
    @override
    def _provider(self) -> str:
        """Where the chat model's calls go"""
        return self.provider

    def _picker(self) -> Runnable[LanguageModelInput, dict | BaseModel]:
        """The chat model asked for a LabelPick, as a call internal to middleware"""
        return self.chat_model.with_structured_output(
            LabelPick, method="function_calling"
        ).with_config(
            metadata={"lc_source": "model_router", **internal_call_metadata()}
        )

    @override
    def _classify(
        self, state: State, questions: dict[str, Question]
    ) -> ClassifierResponse:
        """The label the chat model picks for each question about state"""
        return ClassifierResponse(
            model=self.model,
            answers={
                name: _answer(question, self._picker().invoke(_asked(state, question)))
                for name, question in _choices(questions).items()
            },
        )

    @override
    async def _aclassify(
        self, state: State, questions: dict[str, Question]
    ) -> ClassifierResponse:
        """The label the chat model picks for each question about state"""
        return ClassifierResponse(
            model=self.model,
            answers={
                name: _answer(
                    question, await self._picker().ainvoke(_asked(state, question))
                )
                for name, question in _choices(questions).items()
            },
        )
