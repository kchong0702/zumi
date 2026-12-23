from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from src.app.auth import verified_claims
from src.app.schemas import Claims
from src.features.sources.repository import list_user_sources
from src.features.sources.schemas import UserSource

router = APIRouter(prefix="/sources")


@router.get("")
async def sources(
    request: Request,
    ids: Annotated[list[str], Query(alias="id")],
    claims: Annotated[Claims, Depends(verified_claims)],
) -> list[UserSource]:
    """The caller's sources and images with these ids, as their runs last read them"""
    return await list_user_sources(request.app.state.sessions, claims.user_id, ids)
