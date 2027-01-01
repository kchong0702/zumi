import asyncio
import signal
import socket
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from agent_runtime import AgentRuntime, RuntimeExited
from dependency_injector import providers
from fastapi import FastAPI

from src.agents.prompt_registry import follow_prompts
from src.app.approvals import router as approvals_router
from src.app.container import Container
from src.app.experiments import router as experiments_router
from src.app.handlers.exception import (
    invalid_answer,
    research_off,
    run_refused,
    service_exception,
)
from src.app.learner import router as learner_router
from src.app.routers import api_router
from src.app.sources import router as sources_router
from src.app.usage import router as usage_router
from src.core.config import get_settings
from src.core.exceptions import ServiceException
from src.features.runs.errors import InvalidAnswer, ResearchOff, RunRefused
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
        """Starts the agent runtime and works on the agents' runs until shutdown, and
        ends the process when the runtime stops on its own"""
        message_queue = container.message_queue()
        try:
            async with AgentRuntime.start(container.runtime_settings()) as runtime:
                container.runtime.override(providers.Object(runtime))
                await message_queue.connect(f"{socket.gethostname()}:{uuid4().hex[:8]}")
                runner = container.runner()
                wakes = container.wakes()
                app.state.runner = runner
                app.state.registry = container.clients.zumi_api()
                app.state.checkpointer = container.checkpointer()
                async with runtime.worker(
                    container.graph_handlers(),
                    on_end=runner.handle_end,
                    concurrency=settings.runs.max_workers,
                ):
                    upkeep = [
                        asyncio.create_task(wakes.run()),
                        asyncio.create_task(runner.follow_wakes(wakes.notify)),
                        *(
                            [asyncio.create_task(container.relay().run())]
                            if message_queue.connected
                            else []
                        ),
                        *(
                            [
                                asyncio.create_task(
                                    follow_prompts(settings.prompts.refresh_s)
                                )
                            ]
                            if settings.prompts.source == "mlflow"
                            and settings.mlflow_tracking_uri
                            else []
                        ),
                    ]
                    try:
                        yield
                    finally:
                        for task in upkeep:
                            task.cancel()
                        await asyncio.gather(*upkeep, return_exceptions=True)
        except RuntimeExited:
            structlog.stdlib.get_logger().exception("the agent runtime stopped")
            signal.raise_signal(signal.SIGTERM)
            raise
        finally:
            await message_queue.close()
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
            ResearchOff: research_off,
            InvalidAnswer: invalid_answer,
        },
    )
    app.state.sessions = container.sessions()
    app.state.jwks = container.jwks()
    app.state.auth = settings.auth
    app.state.evals = settings.evals
    app.state.evals_client_id = settings.evals_keycloak_client_id
    app.state.agents = {
        kind: served
        for served in container.executables()
        for kind in served.thread_kinds
    }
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
    app.include_router(usage_router)
    app.include_router(sources_router)
    app.include_router(experiments_router)
    app.include_router(api_router)
    trace_requests(app)
    return app
