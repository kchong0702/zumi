from fastapi import Request
from fastapi.responses import JSONResponse

from src.core.exceptions import ServiceException
from src.features.runs.errors import RunRefused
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
