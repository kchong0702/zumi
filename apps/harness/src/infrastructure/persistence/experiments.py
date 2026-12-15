from typing import Any
from uuid import UUID

from sqlalchemy import Row, Select, insert, select
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence.tables import (
    experiment_declarations,
    experiment_notes,
    experiment_runs,
    runs,
    threads,
)
from src.infrastructure.persistence.types import (
    Declaration,
    ExperimentNote,
    ExperimentRun,
    NewDeclaration,
    NewExperimentRun,
)


def _runs() -> Select[Any]:
    """Experiment runs with their declaration's columns prefixed declaration__"""
    return select(
        *experiment_runs.c,
        *(
            column.label(f"declaration__{column.name}")
            for column in experiment_declarations.c
        ),
    ).join(
        experiment_declarations,
        experiment_declarations.c.id == experiment_runs.c.declaration_id,
    )


def _run(row: Row[Any]) -> ExperimentRun:
    """An experiment run read by _runs"""
    values = row._asdict()
    return ExperimentRun.model_validate(
        {
            **{column.name: values[column.name] for column in experiment_runs.c},
            "declaration": {
                column.name: values[f"declaration__{column.name}"]
                for column in experiment_declarations.c
            },
        }
    )


async def get_run_user_id(engine: AsyncEngine, run_id: str) -> UUID:
    """The user whose thread the run is on"""
    async with engine.connect() as connection:
        return (
            await connection.execute(
                select(threads.c.user_id)
                .join(runs, runs.c.thread_id == threads.c.id)
                .where(runs.c.id == run_id)
            )
        ).scalar_one()


async def create_declaration(engine: AsyncEngine, new: NewDeclaration) -> Declaration:
    """Records a declared experiment and returns it with its id"""
    async with engine.begin() as connection:
        row = (
            await connection.execute(
                insert(experiment_declarations)
                .values(new.model_dump())
                .returning(*experiment_declarations.c)
            )
        ).one()
    return Declaration.model_validate(row._asdict())


async def get_declaration(
    engine: AsyncEngine, declaration_id: int
) -> Declaration | None:
    """The declaration with the id"""
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(*experiment_declarations.c).where(
                    experiment_declarations.c.id == declaration_id
                )
            )
        ).first()
    return None if row is None else Declaration.model_validate(row._asdict())


async def get_latest_declaration(
    engine: AsyncEngine, user_id: UUID, name: str
) -> Declaration | None:
    """The user's latest declaration of the experiment called name"""
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(*experiment_declarations.c)
                .where(
                    experiment_declarations.c.user_id == user_id,
                    experiment_declarations.c.name == name,
                )
                .order_by(experiment_declarations.c.id.desc())
                .limit(1)
            )
        ).first()
    return None if row is None else Declaration.model_validate(row._asdict())


async def create_experiment_run(
    engine: AsyncEngine, new: NewExperimentRun
) -> ExperimentRun:
    """Logs an experiment run and returns it with its id and declaration"""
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
                experiment_declarations.c.user_id == user_id,
                experiment_declarations.c.name == name,
            )
            .order_by(experiment_runs.c.id.desc())
        )
    return [_run(row) for row in rows]


async def list_scope_results(
    engine: AsyncEngine, scope_id: str
) -> dict[int, dict[str, float]]:
    """The metrics each experiment run of the research call scope_id logged, by run
    id"""
    async with engine.connect() as connection:
        rows = await connection.execute(
            select(experiment_runs.c.id, experiment_runs.c.metrics).where(
                experiment_runs.c.scope_id == scope_id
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
                    experiment_notes.c.note, experiment_notes.c.experiment_run_id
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
