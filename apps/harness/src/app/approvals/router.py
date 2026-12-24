from datetime import datetime
from typing import Annotated
from uuid import UUID

from a2ui.core.schema.v1_0.renderer_capabilities import V10Capabilities
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, Json, JsonValue
from pydantic.alias_generators import to_camel
from x0_guardrail import Mode

from src.agents.zumi.approval_choices import (
    get_approval_mode,
    list_always_allowed,
    stop_always_allowing,
)
from src.agents.zumi.approval_policy import POLICY
from src.app.approvals.card import CATALOG_ID, approval_card
from src.app.auth import verified_claims
from src.app.schemas import Claims
from src.features.approvals.enums import ApprovalStatus
from src.features.approvals.repository import list_approvals
from src.features.runs.repository import get_thread

router = APIRouter(prefix="/approvals")


class RendererCapabilities(BaseModel):
    model_config = ConfigDict(frozen=True, use_attribute_docstrings=True)

    v1_0: V10Capabilities | None = Field(default=None, alias="1.0")
    """What the client can draw in A2UI 1.0"""


class ShownApproval(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: str
    """What an answer to it names"""

    run_id: str
    """The run that asked, or that ran it without asking"""

    thread_id: UUID
    """The chat it is in"""

    status: ApprovalStatus
    """Whether it waits for the user, or how it was settled"""

    card: dict[str, JsonValue] | None
    """The A2UI message that shows it, none when the client can't draw it"""


def draws_cards(
    a2ui_renderer_capabilities: Annotated[
        Json[RendererCapabilities] | None, Header()
    ] = None,
) -> bool:
    """Whether the client's A2UI capabilities name the catalog of our cards"""
    return (
        a2ui_renderer_capabilities is not None
        and a2ui_renderer_capabilities.v1_0 is not None
        and CATALOG_ID in a2ui_renderer_capabilities.v1_0.supported_catalog_ids
    )


@router.get("")
async def thread_approvals(
    request: Request,
    thread_id: UUID,
    claims: Annotated[Claims, Depends(verified_claims)],
    cards: Annotated[bool, Depends(draws_cards)],
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ShownApproval]:
    """The actions Zumi asked the caller about or ran without asking, oldest first, of
    the page of the thread's messages before and limit name; 404 when it isn't theirs"""
    sessions = request.app.state.sessions
    if await get_thread(sessions, claims.user_id, thread_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No thread {thread_id}")
    asks_all = (
        await get_approval_mode(request.app.state.learner_store, claims.user_id)
        == Mode.ask
    )
    return [
        ShownApproval(
            id=approval.id,
            run_id=approval.run_id,
            thread_id=thread_id,
            status=approval.status,
            card=approval_card(
                approval,
                not asks_all
                and approval.question is None
                and POLICY.can_always_allow(approval.tool),
            )
            if cards
            else None,
        )
        for approval in await list_approvals(
            sessions,
            thread_id,
            before,
            limit,
            request.app.state.approvals.expires_after,
        )
    ]


@router.get("/always-allowed")
async def always_allowed(
    request: Request, claims: Annotated[Claims, Depends(verified_claims)]
) -> list[str]:
    """The tools the caller always allows"""
    return await list_always_allowed(request.app.state.learner_store, claims.user_id)


@router.delete("/always-allowed/{tool}")
async def ask_again(
    tool: str, request: Request, claims: Annotated[Claims, Depends(verified_claims)]
) -> list[str]:
    """Asks the caller about the tool again, and returns those they still allow"""
    store = request.app.state.learner_store
    await stop_always_allowing(store, claims.user_id, tool)
    return await list_always_allowed(store, claims.user_id)
