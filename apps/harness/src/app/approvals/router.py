from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, JsonValue
from pydantic.alias_generators import to_camel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from z0_guardrail import Mode

from src.agents.zumi.checks.approval_choices import (
    get_approval_mode,
    list_always_allowed,
    stop_always_allowing,
)
from src.agents.zumi.checks.approval_policy import POLICY
from src.auth.dependencies import current_user
from src.auth.schemas import User
from src.db.session import database
from src.features.approvals.enums import ApprovalStatus
from src.features.approvals.schemas import ApprovalQuestion
from src.features.approvals.service import ApprovalService
from src.features.threads.repository import get_thread

router = APIRouter(prefix="/approvals")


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

    run_id: UUID
    """The run that asked, or that ran it without asking"""

    thread_id: UUID
    """The chat it is in"""

    tool: str
    """The tool called, such as gmail_send_message"""

    args: dict[str, JsonValue]
    """What it is called with, as the user edited it when they did"""

    target: dict[str, JsonValue] | None
    """What the call changes, deletes or sends as it was before, named like the tool's
    arguments; none when they say it all"""

    reason: str | None
    """What to know about the call, in one sentence to the user; none when it wasn't
    checked"""

    question: ApprovalQuestion | None
    """What the account's provider, such as Google, asked the user about the call; its
    choices are then the answers"""

    can_always_allow: bool
    """Whether the user may allow every later call too"""

    status: ApprovalStatus
    """Whether it waits for the user, or how it was settled"""


def get_approval_service(
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    request: Request,
) -> ApprovalService:
    """The approval service on the threads' checkpoints and the harness's tables"""
    return ApprovalService(
        sessions,
        request.app.state.runner,
        lambda: request.app.state.checkpointer,
        request.app.state.approvals.expires_after,
    )


@router.get("")
async def thread_approvals(
    request: Request,
    thread_id: UUID,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ShownApproval]:
    """The actions Zumi asked the caller about or ran without asking, oldest first, of
    the page of the thread's messages before and limit name; 404 when it isn't theirs"""
    thread = await get_thread(request.app.state.sessions, user.id, thread_id)
    if thread is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No thread {thread_id}")
    asks_all = await get_approval_mode(request.app.state.store, user.id) == Mode.ASK
    return [
        ShownApproval(
            **approval.model_dump(exclude={"tool_call_id", "expires_at"}),
            thread_id=thread_id,
            can_always_allow=not asks_all
            and approval.question is None
            and POLICY.can_always_allow(approval.tool),
        )
        for approval in await service.list(thread_id, before, limit)
    ]


@router.get("/always-allowed")
async def always_allowed(
    request: Request, user: Annotated[User, Depends(current_user)]
) -> list[str]:
    """The tools the caller always allows"""
    return await list_always_allowed(request.app.state.store, user.id)


@router.delete("/always-allowed/{tool}")
async def ask_again(
    tool: str, request: Request, user: Annotated[User, Depends(current_user)]
) -> list[str]:
    """Asks the caller about the tool again, and returns those they still allow"""
    store = request.app.state.store
    await stop_always_allowing(store, user.id, tool)
    return await list_always_allowed(store, user.id)
