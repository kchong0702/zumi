import hashlib
import json
import shutil
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from src.infrastructure.experiments.errors import ExperimentUnrunnable

EXPERIMENTS = "experiments"
"""The wiki folder holding each experiment's code, in a folder named after it"""

NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{0,62}$"
"""An experiment's name, its folder's: lowercase letters, digits and hyphens"""

METRIC_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"
"""A metric's name, which a citation such as [run_12:accuracy] can name: 1 to 64
letters, digits and _, starting with no digit"""

METRICS_FILE = "metrics.json"
"""The file an experiment's script writes its metrics to, in its folder"""


def code_sha256(script: str, files: Mapping[str, str]) -> str:
    """The SHA-256 of an experiment's script and files, whatever order files are in"""
    return hashlib.sha256(
        json.dumps(
            {"script": script, "files": dict(sorted(files.items()))},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def checked_code(script: str, files: Mapping[str, str], max_bytes: int) -> None:
    """Raises ExperimentUnrunnable unless each path is a plain path inside the
    experiment's folder with no hidden part, none is metrics.json, script is a .py
    file among files and files hold at most max_bytes"""
    for path in files:
        parts = PurePosixPath(path).parts
        if (
            PurePosixPath(path).as_posix() != path
            or PurePosixPath(path).is_absolute()
            or "\\" in path
            or any(part.startswith(".") for part in parts)
        ):
            raise ExperimentUnrunnable(
                f"{path!r} isn't a path inside the experiment's folder"
            )
    if METRICS_FILE in files:
        raise ExperimentUnrunnable(
            f"{METRICS_FILE} must be written by the script when it runs, not given"
        )
    if script not in files or not script.endswith(".py"):
        raise ExperimentUnrunnable(f"The script {script!r} isn't a .py file in files")
    size = sum(len(text.encode()) for text in files.values())
    if size > max_bytes:
        raise ExperimentUnrunnable(f"The code is {size} bytes, more than {max_bytes}")


def read_code(wiki: Path, name: str) -> dict[str, str]:
    """The files of the experiment called name in the wiki checkout at wiki, by path
    from its folder, leaving out hidden ones; raises ExperimentUnrunnable for one that
    isn't UTF-8 text"""
    folder = wiki / EXPERIMENTS / name
    files = {}
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if not path.is_file() or any(
            part.startswith(".") for part in relative.split("/")
        ):
            continue
        try:
            files[relative] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise ExperimentUnrunnable(f"{relative} isn't UTF-8 text") from error
    return files


def write_code(wiki: Path, name: str, files: Mapping[str, str]) -> None:
    """Makes the folder of the experiment called name in the wiki checkout at wiki
    hold exactly files"""
    folder = wiki / EXPERIMENTS / name
    shutil.rmtree(folder, ignore_errors=True)
    for path, text in files.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(text, encoding="utf-8")
