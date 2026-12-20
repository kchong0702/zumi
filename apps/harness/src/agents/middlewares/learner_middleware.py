from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from string import Template
from typing import Annotated, Any, NotRequired, override
from uuid import UUID

import httpx
import structlog
from anthropic import AnthropicError
from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
)
from langchain.agents.middleware.types import PrivateStateAttr
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    HumanMessage,
    SystemMessage,
    get_notification_metadata,
)
from langgraph.config import get_config
from langgraph.runtime import Runtime
from langgraph.store.base import BaseStore
from openai import OpenAIError
from z0_guardrail import untrusted

from src.agents.prompt import read_prompt
from src.core.config import LearnerSettings
from src.features.quizzes.learner_model import (
    SeenHow,
    TopicLevel,
    get_levels,
    record_claim,
    record_seen,
)
from src.features.quizzes.tag_topics import tag_topics


class LearnerState(AgentState):
    topic_lines: NotRequired[Annotated[list[str], PrivateStateAttr]]
    """One line per topic of the turn's message with how well the user knows it"""


@cache
def _levels_prompt() -> Template:
    """What the model is told about how well the user knows the turn's topics"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/learner_middleware.md")
    )


def _line(level: TopicLevel) -> str:
    """The topic's line: its level, its repeat and the level it was last explained at"""
    return "".join(
        [
            f"- {level.topic}: {level.level}",
            "" if level.repeat is None else f", repeat: {level.repeat}",
            ""
            if level.explained is None
            else f", last explained at: {level.explained.level}",
        ]
    )


class LearnerMiddleware(AgentMiddleware[LearnerState]):
    state_schema = LearnerState

    def __init__(
        self,
        store: BaseStore,
        user_id: UUID,
        label_model: Callable[[], BaseChatModel],
        settings: LearnerSettings,
        *,
        claims: bool,
        explains: bool,
    ) -> None:
        """Tags the turn's message with its topics; records the topics the user claims
        when claims, and when explains, tells the model each topic's level and logs it
        as asked"""
        super().__init__()
        self._store = store
        self._user_id = user_id
        self._label_model = label_model
        self._settings = settings
        self._claims = claims
        self._explains = explains

    @override
    async def abefore_agent(
        self, state: LearnerState, runtime: Runtime
    ) -> dict[str, Any]:
        """Tags the turn's message, records claims and seen topics, and keeps the
        topics' lines for the turn; none when tagging fails"""
        message = next(
            message
            for message in reversed(state["messages"])
            if isinstance(message, HumanMessage)
        )
        now = datetime.now(UTC)
        thread_id = get_config()["configurable"].get("thread_id")
        try:
            tags = await tag_topics(
                self._label_model,
                message.text,
                [
                    level.topic
                    for level in await get_levels(
                        self._store,
                        self._user_id,
                        None,
                        now,
                        self._settings,
                        thread_id=thread_id,
                    )
                ],
                self._settings.max_topics,
            )
        except (ValueError, OpenAIError, AnthropicError, httpx.HTTPError):
            structlog.stdlib.get_logger().warning(
                "the turn goes on without the learner model: tagging failed",
                exc_info=True,
            )
            return {"topic_lines": []}
        if self._claims and get_notification_metadata(message) is None:
            for topic in tags.claimed:
                await record_claim(self._store, self._user_id, topic, now)
        if not self._explains:
            return {"topic_lines": []}
        levels = await get_levels(
            self._store,
            self._user_id,
            tags.topics,
            now,
            self._settings,
            thread_id=thread_id,
        )
        for topic in tags.topics:
            await record_seen(
                self._store,
                self._user_id,
                topic,
                SeenHow.asked,
                now,
                self._settings,
                thread_id=thread_id,
            )
        return {"topic_lines": [_line(level) for level in levels]}

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Adds the turn's topic lines to the system prompt inside <topics untrusted>"""
        lines = request.state.get("topic_lines")
        if not lines:
            return await handler(request)
        levels = _levels_prompt().substitute(
            topics=untrusted("topics", "\n".join(lines))
        )
        return await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        {"type": "text", "text": f"\n\n{levels}"},
                    ]
                )
            )
        )
