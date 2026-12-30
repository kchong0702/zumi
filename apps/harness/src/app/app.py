from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.app.approvals import router as approvals_router
from src.app.container import Container
from src.app.experiments import router as experiments_router
from src.app.handlers.exception import invalid_answer, run_refused, service_exception
from src.app.learner import router as learner_router
from src.app.preferences import router as preferences_router
from src.app.routers import api_router
from src.app.sources import router as sources_router
from src.app.usage import router as usage_router
from src.core.config import get_settings
from src.core.exceptions import ServiceException
from src.features.runs.errors import InvalidAnswer, RunRefused
from src.infrastructure import (
    configure_logging,
    configure_metrics,
    configure_run_traces,
    configure_tracing,
    instrument,
    shutdown_metrics,
    shutdown_run_traces,
    shutdown_tracing,
    trace_requests,
)
from src.infrastructure.stores import setup_postgres

_settings = get_settings()


def health_check():
    """Health check endpoint"""
    return {"status": "ok", "version": _settings.app.version}


def create_app(container: Container | None = None) -> FastAPI:
    """Create the FastAPI app, configuring observability for the serving process;
    tests pass a container with overridden providers"""
    container = container or Container()
    settings = container.settings()
    configure_logging(_settings)
    configure_tracing(_settings)
    configure_metrics(_settings)
    configure_run_traces(settings)
    instrument(_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Opens Postgres and keeps runs going; on shutdown hands its runs to
        another process, waits for retains, closes Postgres and flushes metrics and traces"""
        await setup_postgres(
            container.engine(),
            container.pool(),
            settings.database.schema_name,
            container.checkpointer(),
            container.learner_store(),
        )
        app.state.checkpointer = container.checkpointer()
        app.state.learner_store = container.learner_store()
        app.state.memory = container.memory()
        async with container.runner().kept():
            yield
        if app.state.memory is not None:
            await app.state.memory.finish()
        await container.pool().close()
        await container.engine().dispose()
        shutdown_metrics()
        shutdown_tracing()
        shutdown_run_traces(settings.evals.shutdown_grace_s)

    app = FastAPI(
        title=_settings.app.name.upper(),
        version=_settings.app.version,
        lifespan=lifespan,
        exception_handlers={
            ServiceException: service_exception,
            RunRefused: run_refused,
            InvalidAnswer: invalid_answer,
        },
    )
    app.state.sessions = container.sessions()
    app.state.jwks = container.jwks()
    app.state.auth = settings.auth
    app.state.evals = settings.evals
    app.state.evals_client_id = settings.evals_keycloak_client_id
    app.state.agents = {
        kind: served for served in container.agents() for kind in served.thread_kinds
    }
    app.state.runner = container.runner()
    app.state.approvals = settings.approvals
    app.state.deep_research = settings.deep_research
    app.state.learner = settings.learner
    app.state.quiz = settings.quiz
    app.state.spend = settings.spend
    app.state.mark_model = container.sothoth.mark_model
    app.state.experiments = container.experiments()
    app.add_api_route(path="/health", endpoint=health_check, methods=["GET"])
    app.include_router(approvals_router)
    app.include_router(learner_router)
    app.include_router(preferences_router)
    app.include_router(usage_router)
    app.include_router(sources_router)
    app.include_router(experiments_router)
    app.include_router(api_router)
    trace_requests(app)
    return app
