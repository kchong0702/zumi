from pathlib import PurePosixPath

from src.infrastructure.experiments import EXPERIMENTS
from src.infrastructure.sources import MEDIA, SOURCES


def is_note(path: PurePosixPath) -> bool:
    """Whether path, from the wiki's root, is outside the folders that hold no notes"""
    return path.parts[0].lower() not in (EXPERIMENTS, SOURCES, MEDIA) and not any(
        part.startswith(".") for part in path.parts
    )
