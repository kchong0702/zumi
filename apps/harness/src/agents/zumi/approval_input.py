from collections.abc import Callable, Sequence
from typing import override

from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    get_notification_metadata,
)
from pydantic import BaseModel
from z0_guardrail import (
    AgentMessage,
    ChatEntry,
    CheckerModel,
    Outcome,
    PastAction,
    UserMessage,
)


class ApprovalCheckerModel(CheckerModel):
    def __init__(self, model: Callable[[], BaseChatModel]) -> None:
        """Asks a new chat model from model each time"""
        self._model = model

    @override
    async def answer(
        self, instructions: str, question: str, schema: type[BaseModel]
    ) -> object:
        return (
            await self._model()
            .with_structured_output(schema, method="function_calling")
            .ainvoke(
                [SystemMessage(instructions), HumanMessage(question)],
                config={
                    "metadata": {
                        "lc_source": "z0_guardrail",
                        **internal_call_metadata(),
                    }
                },
            )
        )


def _outcome(answer: ToolMessage | None) -> Outcome:
    """What came of a call, by its answer"""
    if answer is None:
        return Outcome.unfinished
    if answer.status != "error":
        return Outcome.done

    metadata = get_notification_metadata(answer)
    if metadata and metadata["source"] == "hitl_interrupt_decision":
        return Outcome.refused
    return Outcome.unknown


def approval_chat(messages: Sequence[AnyMessage], call_id: str) -> list[ChatEntry]:
    """What came before the call of the last message, as the approval check reads it,
    without answers whose call is gone"""
    chat: list[ChatEntry] = []

    for index, message in enumerate(messages):
        if isinstance(message, HumanMessage):
            metadata = get_notification_metadata(message)
            chat.append(
                UserMessage(message.text, metadata["source"] if metadata else None)
            )
        elif isinstance(message, AIMessage):
            chat.append(AgentMessage(message.text))

            for call in message.tool_calls:
                if message is messages[-1] and call["id"] == call_id:
                    break
                answer = next(
                    (
                        later
                        for later in messages[index + 1 :]
                        if isinstance(later, ToolMessage)
                        and later.tool_call_id == call["id"]
                    ),
                    None,
                )
                chat.append(
                    PastAction(
                        call["name"],
                        call["args"],
                        _outcome(answer),
                        answer.text if answer else "",
                    )
                )

    return chat
