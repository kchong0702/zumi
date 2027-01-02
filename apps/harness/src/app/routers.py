from fastapi import APIRouter

from src.features.feedback.router import router as feedback_router
from src.features.runs.router import router as runs_router
from src.features.tasks.router import router as tasks_router
from src.features.threads.router import router as threads_router

api_router = APIRouter()
api_router.include_router(runs_router)
api_router.include_router(threads_router)
api_router.include_router(tasks_router)
api_router.include_router(feedback_router)
