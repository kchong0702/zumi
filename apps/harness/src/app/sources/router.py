from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from src.auth.dependencies import current_user
from src.auth.schemas import User
from src.features.sources.repository import list_user_sources
from src.features.sources.schemas import UserSource

router = APIRouter(prefix="/sources")


@router.get("")
async def sources(
    request: Request,
    ids: Annotated[list[str], Query(alias="id")],
    user: Annotated[User, Depends(current_user)],
) -> list[UserSource]:
    """The caller's sources and images with these ids, as their runs last read them"""
    return await list_user_sources(request.app.state.sessions, user.id, ids)
