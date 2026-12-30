from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, and_, insert, select, true
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import contains_eager

from src.features.experiments import models
from src.features.experiments.enums import Comparison, Verdict
from src.features.experiments.schemas import (
    ExperimentRead,
    ExperimentRunRead,
    ThreadExperiment,
)
from src.features.runs.enums import RunStatus
from src.features.runs.models import Run
from src.features.runs.selects import page_start
from src.shared.author.enums import Author


def _runs() -> Select[tuple[models.ExperimentRun]]:
    """Experiment runs with their experiments"""
    return (
        select(models.ExperimentRun)
        .join(models.ExperimentRun.experiment)
        .options(contains_eager(models.ExperimentRun.experiment))
    )


async def create_experiment(
    sessions: async_sessionmaker[AsyncSession],
    *,
    user_id: UUID,
    name: str,
    hypothesis: str,
    metric_name: str,
    operator: Comparison,
    threshold: float,
    script_path: str,
    files: dict[str, str],
    code_sha256: str,
    author: Author,
    run_id: UUID | None,
) -> ExperimentRead:
    """Records a declared experiment and returns it with its id"""
    async with sessions.begin() as session:
        experiment = await session.scalar(
            insert(models.Experiment)
            .values(
                user_id=user_id,
                name=name,
                hypothesis=hypothesis,
                metric_name=metric_name,
                operator=operator,
                threshold=threshold,
                script_path=script_path,
                files=files,
                code_sha256=code_sha256,
                author=author,
                run_id=run_id,
            )
            .returning(models.Experiment)
        )
        return ExperimentRead.model_validate(experiment, from_attributes=True)


async def get_experiment(
    sessions: async_sessionmaker[AsyncSession], experiment_id: int
) -> ExperimentRead | None:
    """The experiment with the id"""
    async with sessions() as session:
        experiment = await session.get(models.Experiment, experiment_id)
    return (
        None
        if experiment is None
        else ExperimentRead.model_validate(experiment, from_attributes=True)
    )


async def get_latest_experiment(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, name: str
) -> ExperimentRead | None:
    """The newest row of the user's experiment called name, its current code"""
    async with sessions() as session:
        experiment = await session.scalar(
            select(models.Experiment)
            .where(
                models.Experiment.user_id == user_id,
                models.Experiment.name == name,
            )
            .order_by(models.Experiment.id.desc())
            .limit(1)
        )
    return (
        None
        if experiment is None
        else ExperimentRead.model_validate(experiment, from_attributes=True)
    )


async def create_experiment_run(
    sessions: async_sessionmaker[AsyncSession],
    *,
    experiment_id: int,
    started_by: Author,
    started_at: datetime,
    finished_at: datetime,
    exit_code: int,
    output: str,
    metrics: dict[str, float],
    verdict: Verdict,
    error: str | None,
) -> ExperimentRunRead:
    """Logs an experiment run and returns it with its id and experiment"""
    async with sessions.begin() as session:
        run_id = await session.scalar(
            insert(models.ExperimentRun)
            .values(
                experiment_id=experiment_id,
                started_by=started_by,
                started_at=started_at,
                finished_at=finished_at,
                exit_code=exit_code,
                output=output,
                metrics=metrics,
                verdict=verdict,
                error=error,
            )
            .returning(models.ExperimentRun.id)
        )
        run = await session.scalar(_runs().where(models.ExperimentRun.id == run_id))
        return ExperimentRunRead.model_validate(run, from_attributes=True)


async def list_experiment_runs(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, name: str
) -> list[ExperimentRunRead]:
    """Every run of the user's experiment called name, newest first"""
    async with sessions() as session:
        runs = await session.scalars(
            _runs()
            .where(
                models.Experiment.user_id == user_id,
                models.Experiment.name == name,
            )
            .order_by(models.ExperimentRun.id.desc())
        )
        return [
            ExperimentRunRead.model_validate(run, from_attributes=True) for run in runs
        ]


async def list_run_results(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
) -> dict[int, dict[str, float]]:
    """The metrics each experiment run the research agent started in run_id logged, by
    experiment run id"""
    async with sessions() as session:
        rows = await session.execute(
            select(models.ExperimentRun.id, models.ExperimentRun.metrics)
            .join(
                models.Experiment,
                models.Experiment.id == models.ExperimentRun.experiment_id,
            )
            .where(
                models.Experiment.run_id == run_id,
                models.ExperimentRun.started_by == Author.agent,
            )
        )
    return {row.id: row.metrics for row in rows}


async def list_thread_experiments(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    thread_id: UUID,
    before: datetime | None,
    limit: int,
) -> list[ThreadExperiment]:
    """The user's experiments that the runs of a page of the thread's messages declared,
    once for each time the research agent ran one and once for one it didn't, in order"""
    async with sessions() as session:
        rows = await session.execute(
            select(
                models.Experiment,
                models.ExperimentRun,
                Run.status,
            )
            .select_from(models.Experiment)
            .join(Run, Run.id == models.Experiment.run_id)
            .outerjoin(
                models.ExperimentRun,
                and_(
                    models.ExperimentRun.experiment_id == models.Experiment.id,
                    models.ExperimentRun.started_by == Author.agent,
                ),
            )
            .where(
                Run.thread_id == thread_id,
                models.Experiment.user_id == user_id,
                Run.created_at >= page_start(thread_id, before, limit),
                true() if before is None else Run.created_at < before,
            )
            .order_by(models.Experiment.id, models.ExperimentRun.id)
            .options(contains_eager(models.ExperimentRun.experiment))
        )
        return [
            ThreadExperiment(
                experiment=ExperimentRead.model_validate(
                    row.Experiment, from_attributes=True
                ),
                run=None
                if row.ExperimentRun is None
                else ExperimentRunRead.model_validate(
                    row.ExperimentRun, from_attributes=True
                ),
                active=row.status == RunStatus.running,
            )
            for row in rows
        ]
