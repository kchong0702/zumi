from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.auth.dependencies import current_user
from src.auth.schemas import User
from src.db.session import database
from src.features.threads.enums import ThreadKind
from src.features.threads.schemas import (
    DeepResearchProgress,
    MessageRead,
    NewThread,
    ThreadRead,
)
from src.features.threads.service import ThreadService

router = APIRouter()


def get_thread_service(
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    request: Request,
) -> ThreadService:
    """The thread service on the harness's tables, the runner, the agent serving each
    kind and the threads' checkpoints"""
    return ThreadService(
        sessions,
        request.app.state.runner,
        request.app.state.agents,
        lambda: request.app.state.checkpointer,
        request.app.state.deep_research.max_rounds,
    )


async def callers_thread(
    thread_id: str,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[ThreadService, Depends(get_thread_service)],
) -> ThreadRead:
    """One of the caller's threads; 404 when they have none by that id"""
    return await service.get(user.id, thread_id)


@router.post("/threads")
async def open_thread(
    new: NewThread,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[ThreadService, Depends(get_thread_service)],
) -> ThreadRead:
    """The caller's thread of the kind, on the subject for a note thread, made on first
    use; a new thread every time for research; 422 for a kind no agent runs on"""
    return await service.open(user.id, new.kind, new.subject)


@router.get("/threads")
async def thread_list(
    user: Annotated[User, Depends(current_user)],
    service: Annotated[ThreadService, Depends(get_thread_service)],
    kind: ThreadKind | None = None,
    subject: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ThreadRead]:
    """A page of the caller's threads, newest first, only of kind and on subject when
    given"""
    return await service.list(user.id, kind, subject, limit, offset)


@router.get("/deep-research")
async def deep_research_list(
    user: Annotated[User, Depends(current_user)],
    service: Annotated[ThreadService, Depends(get_thread_service)],
) -> list[DeepResearchProgress]:
    """The caller's deep research that waits for them or is running, newest first"""
    return await service.deep_research(user.id)


@router.get("/threads/{thread_id}/messages")
async def thread_transcript(
    thread: Annotated[ThreadRead, Depends(callers_thread)],
    service: Annotated[ThreadService, Depends(get_thread_service)],
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[MessageRead]:
    """The latest messages of one of the caller's threads, oldest first, written before
    before when given"""
    return await service.messages(thread.id, before, limit)
