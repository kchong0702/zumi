from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue

from src.app.approvals.card import approval_card
from src.app.approvals.router import draws_cards
from src.features.approvals.enums import ApprovalStatus
from src.features.approvals.schemas import Approval, ApprovalChoice, ApprovalQuestion

BOUND = {
    "id": "root",
    "component": "ApprovalCard",
    "tool": {"@path": "/tool"},
    "args": {"@path": "/args"},
    "target": {"@path": "/target"},
    "reason": {"@path": "/reason"},
    "question": {"@path": "/question"},
    "status": {"@path": "/status"},
}


def _approval(**changes: object) -> Approval:
    """An email that waits, with changes"""
    return Approval.model_validate(
        {
            "id": "approval-1",
            "run_id": "0b3c5d7e-9f2a-4c6d-8e0a-7d3c9a1e2f4b",
            "tool_call_id": "c1",
            "tool": "gmail_send_message",
            "args": {"to": ["ali@example.com"], "@path": "/args", "cc": None},
            "target": None,
            "reason": "It goes to Ali.",
            "status": "waiting",
            **changes,
        }
    )


def _root(card: dict[str, JsonValue]) -> JsonValue:
    return card["createSurface"]["components"][0]


def test_a_waiting_action_is_a_card_with_a_button_for_each_answer():
    assert approval_card(_approval(), can_always_allow=True) == {
        "version": "1.0",
        "createSurface": {
            "surfaceId": "approval-1",
            "catalogId": "zumi-cards",
            "components": [
                {
                    **BOUND,
                    "allow": {"event": {"name": "allow", "context": {}}},
                    "alwaysAllow": {"event": {"name": "always_allow", "context": {}}},
                    "edited": {"@path": "/edited"},
                    "edit": {
                        "event": {
                            "name": "edit",
                            "context": {"args": {"@path": "/edited"}},
                        }
                    },
                    "deny": {"event": {"name": "deny", "context": {}}},
                }
            ],
            "dataModel": {
                "tool": "gmail_send_message",
                "args": {"to": ["ali@example.com"], "@path": "/args", "cc": None},
                "target": None,
                "reason": "It goes to Ali.",
                "question": None,
                "status": "waiting",
            },
        },
    }


def test_the_providers_question_has_only_its_own_choices():
    question = ApprovalQuestion(
        provider="Google",
        title="Allow Zumi to send this?",
        message="**To** ali@example.com",
        choices=(ApprovalChoice(value="ALLOW_ONCE", label="Allow once", kind="once"),),
    )

    card = approval_card(_approval(question=question), can_always_allow=False)

    assert _root(card) == {
        **BOUND,
        "choices": [
            {
                "label": "Allow once",
                "kind": "once",
                "choose": {
                    "event": {"name": "choose", "context": {"choice": "ALLOW_ONCE"}}
                },
            }
        ],
    }
    assert card["createSurface"]["dataModel"]["question"] == {
        "provider": "Google",
        "title": "Allow Zumi to send this?",
        "message": "**To** ali@example.com",
    }


@pytest.mark.parametrize(
    "status", [status for status in ApprovalStatus if status != ApprovalStatus.waiting]
)
def test_a_settled_action_has_no_buttons(status: ApprovalStatus):
    assert _root(approval_card(_approval(status=status), True)) == BOUND


@pytest.mark.parametrize(
    ("capabilities", "answer"),
    [
        (None, (200, False)),
        ("{}", (200, False)),
        ('{"0.9":{"supportedCatalogIds":["zumi-cards"]}}', (200, False)),
        ('{"1.0":{"supportedCatalogIds":["other"]}}', (200, False)),
        ('{"1.0":{"supportedCatalogIds":["other","zumi-cards"]}}', (200, True)),
        (
            '{"0.9":{"old":1},"1.0":{"supportedCatalogIds":["zumi-cards"]}}',
            (200, True),
        ),
        ("zumi-cards", (422, None)),
    ],
)
def test_a_client_gets_cards_only_when_it_names_their_catalog(
    capabilities: str | None, answer: tuple[int, bool | None]
):
    app = FastAPI()

    @app.get("/")
    def read(cards: Annotated[bool, Depends(draws_cards)]) -> bool:
        """Whether the client gets cards"""
        return cards

    response = TestClient(app).get(
        "/",
        headers={"A2UI-Renderer-Capabilities": capabilities} if capabilities else {},
    )

    assert (response.status_code, response.json() if response.is_success else None) == (
        answer
    )
