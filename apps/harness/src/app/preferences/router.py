from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from langgraph.store.base import BaseStore
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from src.app.auth import verified_claims
from src.app.schemas import Claims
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


async def get_preferences(store: BaseStore, user_id: UUID) -> Preferences:
    """The user's preferences, with the default for each they never set"""
    item = await store.aget(("users", str(user_id), "preferences"), "follow_up")
    return Preferences() if item is None else Preferences(follow_up=item.value["value"])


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
    """Saves the caller's preferences, which apply to the messages they send from now
    on"""
    await request.app.state.learner_store.aput(
        ("users", str(claims.user_id), "preferences"),
        "follow_up",
        {"value": preferences.follow_up},
    )
    return preferences
