from fastapi import Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from src.core.exceptions import ServiceException
from src.features.runs.errors import InvalidAnswer, ResearchOff, RunRefused
from src.features.runs.schemas import RunConflict


async def service_exception(_: Request, error: ServiceException) -> JSONResponse:
    """Answers a ServiceException with its status code and message"""
    return JSONResponse(
        status_code=error.status_code, content={"detail": error.message}
    )


async def run_refused(_: Request, error: RunRefused) -> JSONResponse:
    """Answers a refused run with why and the run already running on its thread"""
    return JSONResponse(
        status_code=error.status_code,
        content={
            "detail": RunConflict(
                message=error.message, run_id=error.run_id
            ).model_dump(mode="json", by_alias=True)
        },
    )


async def research_off(_: Request, error: ResearchOff) -> JSONResponse:
    """Answers a run that needs research the user switched off with why and its
    code"""
    return JSONResponse(
        status_code=error.status_code,
        content={"detail": {"code": error.code, "message": error.message}},
    )


async def invalid_answer(request: Request, error: InvalidAnswer) -> JSONResponse:
    """Answers an answer that fits no action as FastAPI answers an invalid request"""
    return await request_validation_exception_handler(
        request, RequestValidationError(error.errors)
    )
