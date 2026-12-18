from typing import Any
from uuid import UUID

from sqlalchemy import Row, Select, insert, select
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence.enums import ExperimentAuthor
from src.infrastructure.persistence.tables import (
    experiment_notes,
    experiment_runs,
    experiments,
)
from src.infrastructure.persistence.types import (
    Experiment,
    ExperimentNote,
    ExperimentRun,
    NewExperiment,
    NewExperimentRun,
)


def _runs() -> Select[Any]:
    """Experiment runs with their experiment's columns prefixed experiment__"""
    return select(
        *experiment_runs.c,
        *(column.label(f"experiment__{column.name}") for column in experiments.c),
    ).join(
        experiments,
        experiments.c.id == experiment_runs.c.experiment_id,
    )


def _run(row: Row[Any]) -> ExperimentRun:
    """An experiment run read by _runs"""
    values = row._asdict()
    return ExperimentRun.model_validate(
        {
            **{column.name: values[column.name] for column in experiment_runs.c},
            "experiment": {
                column.name: values[f"experiment__{column.name}"]
                for column in experiments.c
            },
        }
    )


async def create_experiment(engine: AsyncEngine, new: NewExperiment) -> Experiment:
    """Records a declared experiment and returns it with its id"""
    async with engine.begin() as connection:
        row = (
            await connection.execute(
                insert(experiments).values(new.model_dump()).returning(*experiments.c)
            )
        ).one()
    return Experiment.model_validate(row._asdict())


async def get_experiment(engine: AsyncEngine, experiment_id: int) -> Experiment | None:
    """The experiment with the id"""
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(*experiments.c).where(experiments.c.id == experiment_id)
            )
        ).first()
    return None if row is None else Experiment.model_validate(row._asdict())


async def get_latest_experiment(
    engine: AsyncEngine, user_id: UUID, name: str
) -> Experiment | None:
    """The newest row of the user's experiment called name, its current code"""
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(*experiments.c)
                .where(
                    experiments.c.user_id == user_id,
                    experiments.c.name == name,
                )
                .order_by(experiments.c.id.desc())
                .limit(1)
            )
        ).first()
    return None if row is None else Experiment.model_validate(row._asdict())


async def create_experiment_run(
    engine: AsyncEngine, new: NewExperimentRun
) -> ExperimentRun:
    """Logs an experiment run and returns it with its id and experiment"""
    async with engine.begin() as connection:
        run_id = (
            await connection.execute(
                insert(experiment_runs)
                .values(new.model_dump())
                .returning(experiment_runs.c.id)
            )
        ).scalar_one()
        row = (
            await connection.execute(_runs().where(experiment_runs.c.id == run_id))
        ).one()
    return _run(row)


async def list_experiment_runs(
    engine: AsyncEngine, user_id: UUID, name: str
) -> list[ExperimentRun]:
    """Every run of the user's experiment called name, newest first"""
    async with engine.connect() as connection:
        rows = await connection.execute(
            _runs()
            .where(
                experiments.c.user_id == user_id,
                experiments.c.name == name,
            )
            .order_by(experiment_runs.c.id.desc())
        )
    return [_run(row) for row in rows]


async def list_run_results(
    engine: AsyncEngine, run_id: str
) -> dict[int, dict[str, float]]:
    """The metrics each experiment run the research agent started in run_id logged, by
    experiment run id"""
    async with engine.connect() as connection:
        rows = await connection.execute(
            select(experiment_runs.c.id, experiment_runs.c.metrics)
            .join(
                experiments,
                experiments.c.id == experiment_runs.c.experiment_id,
            )
            .where(
                experiments.c.run_id == run_id,
                experiment_runs.c.started_by == ExperimentAuthor.research_agent,
            )
        )
    return {row.id: row.metrics for row in rows}


async def get_experiment_note(
    engine: AsyncEngine, user_id: UUID, name: str
) -> ExperimentNote | None:
    """The note the user's experiment called name is in"""
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(
                    experiment_notes.c.note_path, experiment_notes.c.experiment_run_id
                ).where(
                    experiment_notes.c.user_id == user_id,
                    experiment_notes.c.name == name,
                )
            )
        ).first()
    return None if row is None else ExperimentNote.model_validate(row._asdict())


async def create_or_update_experiment_note(
    engine: AsyncEngine, user_id: UUID, name: str, note: ExperimentNote
) -> None:
    """Records that the user's experiment called name is in note, showing its run"""
    async with engine.begin() as connection:
        await connection.execute(
            upsert(experiment_notes)
            .values(user_id=user_id, name=name, **note.model_dump())
            .on_conflict_do_update(
                index_elements=[experiment_notes.c.user_id, experiment_notes.c.name],
                set_=note.model_dump(),
            )
        )
