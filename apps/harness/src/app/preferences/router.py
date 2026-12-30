from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from langgraph.store.base import BaseStore
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel
from x0_guardrail import Mode

from src.agents.zumi.approval_choices import get_approval_mode, set_approval_mode
from src.auth.dependencies import current_user
from src.auth.schemas import User
from src.core.config import SpendSettings, get_settings
from src.features.runs.enums import Delivery

router = APIRouter(prefix="/preferences")

RESEARCH = "research"
"""The capability that is the research agent, in capabilities_off"""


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

    approvals: Mode = Mode.auto
    """When Zumi asks the user before it changes something"""

    capabilities_off: tuple[
        Annotated[str, StringConstraints(min_length=1, max_length=100)], ...
    ] = Field(default=(), max_length=100)
    """What the user switched off: research, or marketplace items by their ids"""

    run_limit: float = Field(
        default_factory=lambda: get_settings().spend.run_limit,
        gt=0,
        allow_inf_nan=False,
    )
    """The most one run may cost"""

    daily_limit: float = Field(
        default_factory=lambda: get_settings().spend.daily_limit,
        gt=0,
        allow_inf_nan=False,
    )
    """The most the user's runs may spend in a UTC day"""

    def limited(self, spend: SpendSettings) -> SpendSettings:
        """spend with the user's own limits"""
        return spend.model_copy(
            update={"run_limit": self.run_limit, "daily_limit": self.daily_limit}
        )


async def get_preferences(store: BaseStore, user_id: UUID) -> Preferences:
    """The user's preferences, with the default for each they never set"""
    saved = {"approvals": await get_approval_mode(store, user_id)}
    for name in ("follow_up", "capabilities_off", "run_limit", "daily_limit"):
        item = await store.aget(("users", str(user_id), "preferences"), name)
        if item is not None:
            saved[name] = item.value["value"]
    return Preferences.model_validate(saved)


@router.get("")
async def preferences(
    request: Request, user: Annotated[User, Depends(current_user)]
) -> Preferences:
    """The caller's preferences"""
    return await get_preferences(request.app.state.learner_store, user.id)


@router.put("")
async def set_preferences(
    preferences: Preferences,
    request: Request,
    user: Annotated[User, Depends(current_user)],
) -> Preferences:
    """Saves the preferences given, which apply from now on, and returns them all"""
    store = request.app.state.learner_store
    for name, value in preferences.model_dump(
        mode="json", exclude_unset=True, exclude={"approvals"}
    ).items():
        await store.aput(("users", str(user.id), "preferences"), name, {"value": value})
    if "approvals" in preferences.model_fields_set:
        await set_approval_mode(store, user.id, preferences.approvals)
    return await get_preferences(store, user.id)
