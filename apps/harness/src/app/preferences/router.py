from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from langgraph.store.base import BaseStore
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from src.agents.zumi.approval_choices import get_approval_mode, set_approval_mode
from src.app.auth import verified_claims
from src.app.schemas import Claims
from src.features.approvals.enums import ApprovalMode
from src.features.runs.enums import Delivery

router = APIRouter(prefix="/preferences")


class Preferences(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    follow_up: Literal[Delivery.queue, Delivery.steer] = Delivery.queue
    """What a message the user sends while a run holds its thread does: waits for the
    run to end, or joins the run before its next model call"""

    approvals: ApprovalMode = ApprovalMode.auto
    """When Zumi asks the user before it changes something: when it matters, or
    always"""


async def get_preferences(store: BaseStore, user_id: UUID) -> Preferences:
    """The user's preferences, with the default for each they never set"""
    item = await store.aget(("users", str(user_id), "preferences"), "follow_up")
    return Preferences(
        follow_up=Delivery.queue if item is None else item.value["value"],
        approvals=await get_approval_mode(store, user_id),
    )


@router.get("")
async def preferences(
    request: Request, claims: Annotated[Claims, Depends(verified_claims)]
) -> Preferences:
    """The caller's preferences"""
    return await get_preferences(request.app.state.learner_store, claims.user_id)


@router.put("")
async def set_preferences(
    preferences: Preferences,
    request: Request,
    claims: Annotated[Claims, Depends(verified_claims)],
) -> Preferences:
    """Saves the preferences given, which apply from now on, and returns them all"""
    store = request.app.state.learner_store
    if "follow_up" in preferences.model_fields_set:
        await store.aput(
            ("users", str(claims.user_id), "preferences"),
            "follow_up",
            {"value": preferences.follow_up},
        )
    if "approvals" in preferences.model_fields_set:
        await set_approval_mode(store, claims.user_id, preferences.approvals)
    return await get_preferences(store, claims.user_id)
