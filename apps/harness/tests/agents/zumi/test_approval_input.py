from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    add_notification_metadata,
)
from z0_guardrail import AgentMessage, Outcome, PastAction, UserMessage

from src.agents.zumi.checks.approval_input import approval_chat


def _calls(*ids: str, text: str = "") -> AIMessage:
    """A model message that says text and sends an email with each id"""
    return AIMessage(
        text, tool_calls=[{"id": id, "name": "send", "args": {"to": id}} for id in ids]
    )


def test_the_chat_ends_before_the_call_the_check_decides_on():
    messages = [
        HumanMessage("Email Ali"),
        _calls("1", text="On it."),
        ToolMessage("Sent", tool_call_id="1"),
        add_notification_metadata(HumanMessage("Done"), source="async_subagent"),
        add_notification_metadata(HumanMessage("Morning brief"), source="schedule"),
        _calls("2", "3", "4"),
    ]

    assert approval_chat(messages, "3") == [
        UserMessage("Email Ali"),
        AgentMessage("On it."),
        PastAction("send", {"to": "1"}, Outcome.DONE, "Sent"),
        UserMessage("Done", through="async_subagent"),
        UserMessage("Morning brief", through="schedule"),
        AgentMessage(""),
        PastAction("send", {"to": "2"}, Outcome.UNFINISHED),
    ]


def test_an_action_the_user_denied_is_not_one_that_failed():
    messages = [
        _calls("1", "2"),
        add_notification_metadata(
            ToolMessage("Rejected", tool_call_id="1", status="error"),
            source="hitl_interrupt_decision",
        ),
        ToolMessage("It didn't answer", tool_call_id="2", status="error"),
        _calls("3"),
    ]

    assert [
        entry.outcome
        for entry in approval_chat(messages, "3")
        if isinstance(entry, PastAction)
    ] == [Outcome.REFUSED, Outcome.UNKNOWN]


def test_a_call_id_used_again_takes_the_answer_after_its_own_call():
    messages = [
        _calls("1"),
        ToolMessage("First", tool_call_id="1"),
        _calls("1"),
        ToolMessage("Second", tool_call_id="1"),
        _calls("2"),
    ]

    assert [
        entry.answer
        for entry in approval_chat(messages, "2")
        if isinstance(entry, PastAction)
    ] == ["First", "Second"]
