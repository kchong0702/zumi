from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.app.handlers.exception import run_refused, service_exception
from src.core.config import get_settings
from src.core.exceptions import ServiceException
from src.features.runs.errors import RunRefused
from src.infrastructure import (
    configure_logging,
    configure_metrics,
    configure_tracing,
    instrument,
    shutdown_metrics,
    shutdown_tracing,
)

_settings = get_settings()


def health_check():
    """Health check endpoint"""
    return {"status": "ok", "version": _settings.app.version}


def create_app() -> FastAPI:
    """Create the FastAPI app, configuring observability for the serving process"""
    configure_logging(_settings)
    configure_tracing(_settings)
    configure_metrics(_settings)
    instrument(_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Flushes metrics and traces on shutdown"""
        yield
        shutdown_metrics()
        shutdown_tracing()

    app = FastAPI(
        title=_settings.app.name.upper(),
        version=_settings.app.version,
        lifespan=lifespan,
        exception_handlers={
            ServiceException: service_exception,
            RunRefused: run_refused,
        },
    )
    app.add_api_route(path="/health", endpoint=health_check, methods=["GET"])
    return app
