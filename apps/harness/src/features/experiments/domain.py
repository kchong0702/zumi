from pathlib import PurePosixPath
from uuid import UUID

from src.features.experiments.schemas import (
    ShownExperiment,
    ShownPrediction,
    ThreadExperiment,
)
from src.infrastructure.experiments import EXPERIMENTS, experiment_card, rendered
from src.infrastructure.sources import MEDIA, SOURCES


def is_note(path: PurePosixPath) -> bool:
    """Whether path, from the wiki's root, is outside the folders that hold no notes"""
    return path.parts[0].lower() not in (EXPERIMENTS, SOURCES, MEDIA) and not any(
        part.startswith(".") for part in path.parts
    )


def shown_experiments(
    found: list[ThreadExperiment], running: set[UUID]
) -> list[ShownExperiment]:
    """The experiments of found as the app shows them, in found's order: each one with
    a run that ended, and the newest of a name whose research run is in running"""
    newest = {shown.experiment.name: shown.experiment.id for shown in found}
    return [
        ShownExperiment(
            run_id=shown.experiment.run_id,
            name=shown.experiment.name,
            claim=shown.experiment.hypothesis,
            prediction=ShownPrediction(
                metric=shown.experiment.metric_name,
                operator=shown.experiment.operator,
                threshold=rendered(shown.experiment.threshold),
            ),
            run=None if card is None else card.run,
            verdict=None if card is None else card.verdict,
            result={} if card is None else card.result,
            duration_ms=None if card is None else card.duration_ms,
            code_path=None
            if shown.experiment.run_id in running
            else f"{EXPERIMENTS}/{shown.experiment.name}",
        )
        for shown in found
        if shown.experiment.run_id is not None
        and (
            shown.run is not None
            or (
                shown.experiment.run_id in running
                and newest[shown.experiment.name] == shown.experiment.id
            )
        )
        for card in [None if shown.run is None else experiment_card(shown.run)]
    ]
