from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from src.app import agui, sources
from src.app.container import Container
from src.app.experiments import router as experiments_router
from src.app.learner import router as learner_router
from src.infrastructure import (
    configure_logging,
    configure_metrics,
    configure_run_traces,
    configure_tracing,
    instrument,
    shutdown_metrics,
    shutdown_run_traces,
    shutdown_tracing,
)
from src.infrastructure.persistence import open_postgres


def health_check(request: Request) -> dict[str, str]:
    """Reports that the server is up, with its version"""
    return {"status": "ok", "version": request.app.version}


@asynccontextmanager
async def _lifespan(app: FastAPI, container: Container) -> AsyncIterator[None]:
    """Opens Postgres with LangGraph's tables, gives app the learner model's store and
    the memory store, and keeps runs going while the app runs, then hands this process's runs over, closes
    Postgres and flushes telemetry and run traces"""
    await open_postgres(
        container.engine(),
        container.pool(),
        container.settings().database.schema_name,
        container.checkpointer(),
        container.learner_store(),
    )
    app.state.learner_store = container.learner_store()
    app.state.memory = container.memory()
    async with container.runner().kept():
        yield
    await container.pool().close()
    await container.engine().dispose()
    await container.upkeep_engine().dispose()
    shutdown_metrics()
    shutdown_tracing()
    shutdown_run_traces(container.settings().evals.shutdown_grace_s)


def create_app(container: Container | None = None) -> FastAPI:
    """Creates the FastAPI app serving the container's agents over AG-UI, with
    logging, tracing, metrics and run traces configured"""
    container = container or Container()
    settings = container.settings()
    configure_logging(settings)
    configure_tracing(settings)
    configure_metrics(settings)
    configure_run_traces(settings)
    instrument(settings)
    app = FastAPI(
        title=settings.app.name.upper(),
        version=settings.app.version,
        lifespan=lambda app: _lifespan(app, container),
    )
    app.state.engine = container.engine()
    app.state.jwks = container.jwks()
    app.state.auth = settings.auth
    app.state.evals = settings.evals
    app.state.evals_client_id = settings.evals_client_id
    app.state.agents = {served.name: served for served in container.agents()}
    app.state.runner = container.runner()
    app.state.learner = settings.learner
    app.state.quiz = settings.quiz
    app.state.experiments = container.experiments()
    app.state.source_checker = container.source_checker()
    app.add_api_route(path="/health", endpoint=health_check, methods=["GET"])
    app.include_router(learner_router)
    app.include_router(experiments_router)
    app.include_router(sources.router)
    app.include_router(agui.router)
    return app
