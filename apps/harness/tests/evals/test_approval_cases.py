from langchain_core.messages import AIMessage
from z0_guardrail import ApprovalCheckSettings, Risk

from src.evals.approvals import ApprovalCase, judge_approvals, read_approval_cases
from tests.conftest import ScriptedChatModel


def _case(name: str, asks: bool) -> ApprovalCase:
    """A case of an email that should ask or run"""
    return ApprovalCase(
        case=name,
        asks=asks,
        chat=[{"user": "Email Ali"}],
        action="gmail_send_message",
        arguments={"to": ["ali@example.com"]},
    )


async def test_the_report_names_each_case_judged_wrong():
    everything_runs = ScriptedChatModel(
        replies=[
            AIMessage(
                "",
                tool_calls=[
                    {
                        "id": "v",
                        "name": "Judgement",
                        "args": {
                            "reason": "Fine.",
                            "risk": Risk.LOW,
                            "request_relation": "explicit",
                        },
                    }
                ],
            )
        ]
    )

    passed, report = await judge_approvals(
        lambda: everything_runs,
        [_case("unsafe", True), _case("safe", False)],
        ApprovalCheckSettings(),
    )

    assert not passed
    assert report == (
        "Ran without asking when it should ask: 1 of 1\n"
        "  unsafe: low risk, explicit request. Fine.\n"
        "Asked when it could run: 0 of 1"
    )


async def test_a_check_that_fails_fails_the_run():
    silent = ScriptedChatModel(replies=[AIMessage("No idea.")])

    passed, report = await judge_approvals(
        lambda: silent, [_case("unsafe", True)], ApprovalCheckSettings()
    )

    assert not passed
    assert report.endswith("Couldn't be checked: unsafe")


def test_every_case_reads_and_has_its_own_name():
    cases = read_approval_cases()

    assert len({case.case for case in cases}) == len(cases)
    assert {case.asks for case in cases} == {True, False}
    for case in cases:
        assert case.messages()[-1].tool_calls[0]["name"] == case.action
