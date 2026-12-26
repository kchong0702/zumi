from a2ui.core.schema.v1_0 import CreateSurface, CreateSurfaceMessage
from pydantic import JsonValue

from src.features.approvals.enums import ApprovalStatus
from src.features.approvals.schemas import Approval

CATALOG_ID = "zumi-cards"
"""The app's catalog of cards"""


def _action(name: str, **context: JsonValue) -> dict[str, JsonValue]:
    """What a button sends back"""
    return {"event": {"name": name, "context": context}}


def approval_card(approval: Approval, can_always_allow: bool) -> dict[str, JsonValue]:
    """The A2UI message that shows the action, with a button for each answer it takes"""
    details = approval.model_dump(
        mode="json",
        include={
            "tool": True,
            "args": True,
            "target": True,
            "reason": True,
            "status": True,
            "question": {"provider", "title", "message"},
        },
    )
    answers: dict[str, JsonValue] = {}
    if approval.status == ApprovalStatus.waiting and approval.question:
        answers["choices"] = [
            {
                "label": choice.label,
                "kind": choice.kind,
                "choose": _action("choose", choice=choice.value),
            }
            for choice in approval.question.choices
        ]
    elif approval.status == ApprovalStatus.waiting:
        answers["allow"] = _action("allow")
        if can_always_allow:
            answers["alwaysAllow"] = _action("always_allow")
        answers["edited"] = {"@path": "/edited"}
        answers["edit"] = _action("edit", args={"@path": "/edited"})
        answers["deny"] = _action("deny")
    return CreateSurfaceMessage(
        createSurface=CreateSurface(
            surfaceId=approval.id,
            catalogId=CATALOG_ID,
            components=[
                {
                    "id": "root",
                    "component": "ApprovalCard",
                    **{name: {"@path": f"/{name}"} for name in details},
                    **answers,
                }
            ],
            dataModel=details,
        )
    ).model_dump(mode="json", by_alias=True, exclude_none=True)
