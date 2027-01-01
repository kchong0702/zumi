from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path
from string import Template

from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, ConfigDict
from z0_guardrail import HELPER_TRUST, Origin

from src.agents.prompt import read_prompt


class TopicTags(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    topics: list[str]
    """The topics the message asks or talks about, most central first"""


@cache
def _tag_prompt() -> Template:
    """What the model is asked to name a message's topics with"""
    return Template(read_prompt(Path(__file__).parent / "prompts/tag_topics.md"))


async def tag_topics(
    model: Callable[[], BaseChatModel],
    message: str,
    known: Sequence[str],
    max_topics: int,
) -> list[str]:
    """The first max_topics topics of message, as a new chat model from model names
    them, reusing the names of known topics"""
    tags = TopicTags.model_validate(
        await model()
        .with_structured_output(TopicTags, method="function_calling")
        .ainvoke(
            [
                HumanMessage(
                    _tag_prompt().substitute(
                        max_topics=max_topics,
                        message=HELPER_TRUST.wrap_untrusted(
                            "message", message, Origin.USER
                        ),
                        topics=HELPER_TRUST.wrap_untrusted(
                            "topics", "\n".join(known), Origin.AI
                        ),
                    )
                )
            ],
            config={"metadata": {"lc_source": "learner", **internal_call_metadata()}},
        )
    )
    return tags.topics[:max_topics]
