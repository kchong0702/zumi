from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path
from typing import Any, override

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelChoice,
    ModelRouterMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, get_notification_metadata

from src.agents.middlewares.chat_model_classifier import ChatModelClassifier
from src.agents.prompt import read_prompt
from src.agents.registry import Agent
from src.core.config import ModelRouterSettings, ModelSettings


@cache
def _route_question() -> str:
    """What the model router's classifier is asked to pick a model by"""
    return read_prompt(Path(__file__).parents[1] / "prompts/model_router.md")


class _UserMessageRouter(ModelRouterMiddleware):
    def __init__(
        self,
        *,
        skipped: str | None,
        choices: Mapping[str, ModelChoice],
        instructions: str,
        classifier: ChatModelClassifier,
    ) -> None:
        """LangChain's router, routing on the latest human message whose notification
        source isn't skipped"""
        super().__init__(
            choices=choices, instructions=instructions, classifier=classifier
        )
        self._skipped = skipped
        """The notification source of messages the router doesn't route on"""

    @override
    def _latest_human_message(self, state: Mapping[str, Any]) -> HumanMessage:
        """The latest human message, not one with the skipped notification source"""
        return super()._latest_human_message(
            {
                **state,
                "messages": [
                    message
                    for message in state["messages"]
                    if self._skipped is None
                    or (get_notification_metadata(message) or {}).get("source")
                    != self._skipped
                ],
            }
        )


def model_router_middleware(
    agent: Agent,
    model: Callable[..., BaseChatModel],
    router: ModelRouterSettings,
    classifier: Callable[[], BaseChatModel],
    models: Mapping[str, ModelSettings],
    skipped: str | None = None,
) -> list[AgentMiddleware]:
    """LangChain's router, running agent on the choice classifier picks from the latest
    human message not from skipped; none while router is off or agent has no choices"""
    if not router.enabled or not agent.choices:
        return []
    return [
        _UserMessageRouter(
            skipped=skipped,
            choices={
                name: ModelChoice(
                    model(
                        choice.model,
                        reasoning_effort=agent.reasoning_effort,
                    ),
                    choice.criteria,
                )
                for name, choice in agent.choices.items()
            },
            instructions=_route_question(),
            classifier=ChatModelClassifier(
                model=router.classifier_model,
                provider=models[router.classifier_model].provider,
                chat_model=classifier(),
            ),
        )
    ]
