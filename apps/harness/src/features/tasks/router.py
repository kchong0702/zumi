from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Security, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.auth.dependencies import current_user
from src.auth.schemas import User
from src.core.runners.runner import Runner
from src.db.session import database
from src.features.runs.router import runner
from src.features.tasks.schemas import (
    RunCreate,
    TaskRunRead,
    TaskThreadRead,
    ThreadCreate,
    ThreadSearch,
)
from src.features.tasks.service import TaskService

router = APIRouter(prefix="/tasks")


def get_task_service(
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(database)],
    runs: Annotated[Runner, Depends(runner)],
    request: Request,
) -> TaskService:
    """The task service on the harness's tables and the runner"""
    return TaskService(sessions, runs, request.app.state.deep_research.max_report_chars)


@router.post("/threads")
async def create_thread(
    thread: ThreadCreate,
    user: Annotated[User, Security(current_user, scopes=["tasks"])],
    service: Annotated[TaskService, Depends(get_task_service)],
) -> TaskThreadRead:
    """A new task thread of the caller's thread metadata.parent_thread_id"""
    return await service.create_thread(user.id, thread.metadata.parent_thread_id)


@router.post("/threads/search")
async def search_threads(
    search: ThreadSearch,
    user: Annotated[User, Security(current_user, scopes=["tasks"])],
    service: Annotated[TaskService, Depends(get_task_service)],
) -> list[TaskThreadRead]:
    """A page of the caller's task threads, newest first"""
    return await service.search(user.id, search.ids, search.limit, search.offset)


@router.get("/threads/{thread_id}")
async def get_thread(
    thread_id: UUID,
    user: Annotated[User, Security(current_user, scopes=["tasks"])],
    service: Annotated[TaskService, Depends(get_task_service)],
) -> TaskThreadRead:
    """One of the caller's task threads"""
    return await service.get_thread(user.id, thread_id)


@router.post("/threads/{thread_id}/runs")
async def create_run(
    thread_id: UUID,
    run: RunCreate,
    zumi_run_id: Annotated[UUID, Header(alias="Run-Id")],
    user: Annotated[User, Security(current_user, scopes=["tasks"])],
    service: Annotated[TaskService, Depends(get_task_service)],
) -> TaskRunRead:
    """Queues the research agent on the message on the caller's task thread, once
    per message of the caller's Zumi run Run-Id"""
    return await service.create_run(user.id, thread_id, zumi_run_id, run)


@router.get("/threads/{thread_id}/runs")
async def list_runs(
    thread_id: UUID,
    user: Annotated[User, Security(current_user, scopes=["tasks"])],
    service: Annotated[TaskService, Depends(get_task_service)],
    limit: Annotated[int, Query(ge=1, le=1000)] = 10,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[TaskRunRead]:
    """A page of the runs of the caller's task thread, newest first"""
    return await service.list_runs(user.id, thread_id, limit, offset)


@router.get("/threads/{thread_id}/runs/{run_id}")
async def get_run(
    thread_id: UUID,
    run_id: UUID,
    user: Annotated[User, Security(current_user, scopes=["tasks"])],
    service: Annotated[TaskService, Depends(get_task_service)],
) -> TaskRunRead:
    """A run of the caller's task thread"""
    return await service.get_run(user.id, thread_id, run_id)


@router.post(
    "/threads/{thread_id}/runs/{run_id}/cancel",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def cancel_run(
    thread_id: UUID,
    run_id: UUID,
    user: Annotated[User, Security(current_user, scopes=["tasks"])],
    service: Annotated[TaskService, Depends(get_task_service)],
    action: Literal["interrupt"] = "interrupt",
) -> None:
    """Cancels a run of the caller's task thread"""
    await service.cancel(user.id, thread_id, run_id)
