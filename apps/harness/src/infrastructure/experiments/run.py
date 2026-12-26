import asyncio
import re
import shlex
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4

import structlog
from e2b import AsyncSandbox, CommandExitException, TimeoutException
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import ExperimentSettings
from src.features.experiments.enums import Comparison, Verdict
from src.features.experiments.repository import create_experiment_run
from src.features.experiments.schemas import ExperimentRead, ExperimentRunRead
from src.infrastructure.experiments.code import METRIC_PATTERN, METRICS_FILE
from src.infrastructure.experiments.errors import ExperimentUnrunnable
from src.shared.author.enums import Author

_METRICS = TypeAdapter(
    dict[str, Annotated[float, Field(strict=True, allow_inf_nan=False)]]
)
"""metrics.json: an object of finite numbers by name"""


def _metrics(written: str, max_bytes: int) -> tuple[dict[str, float], str | None]:
    """The metrics in metrics.json as the script wrote it, or why it can't be
    logged"""
    if len(written.encode()) > max_bytes:
        return {}, f"{METRICS_FILE} is longer than {max_bytes} bytes"
    try:
        metrics = _METRICS.validate_json(written)
    except ValidationError:
        return {}, f"{METRICS_FILE} isn't a JSON object of finite numbers by name"
    if not all(re.fullmatch(METRIC_PATTERN, name) for name in metrics):
        return {}, (
            f"{METRICS_FILE} names a metric that isn't 1 to 64 letters, digits and _, "
            "starting with no digit"
        )
    return metrics, None


def _meets(value: float, comparison: Comparison, threshold: float) -> bool:
    """Whether value compares with threshold as comparison says"""
    match comparison:
        case Comparison.above:
            return value > threshold
        case Comparison.at_least:
            return value >= threshold
        case Comparison.below:
            return value < threshold
        case Comparison.at_most:
            return value <= threshold


async def _ran(
    sandbox: AsyncSandbox,
    settings: ExperimentSettings,
    experiment: ExperimentRead,
    printed: Callable[[str], None],
) -> tuple[datetime, datetime, int, dict[str, float], str | None]:
    """When the experiment's script started and ended, run on its files in a folder
    of their own in sandbox handing printed what it prints, its exit code, metrics and
    failure"""
    folder = f"{settings.folder}/{uuid4().hex}"
    for path, text in experiment.files.items():
        await sandbox.files.write(f"{folder}/{path}", text.encode())
    started_at = datetime.now(UTC)
    exit_code, error = 0, None
    try:
        async with asyncio.timeout(settings.timeout_s):
            await sandbox.commands.run(
                f"cd {shlex.quote(folder)} && python -u {shlex.quote(experiment.script_path)}",
                on_stdout=printed,
                on_stderr=printed,
                timeout=0,
                retain_output=False,
            )
    except CommandExitException as exited:
        exit_code = exited.exit_code
        error = f"The script exited with code {exit_code}"
    except TimeoutError:
        exit_code, error = -1, f"The script ran longer than {settings.timeout_s} s"
    finished_at = datetime.now(UTC)
    if error is not None:
        return started_at, finished_at, exit_code, {}, error
    try:
        written = await sandbox.commands.run(
            f"cd {shlex.quote(folder)} && head -c {settings.max_metrics_bytes + 1} {METRICS_FILE}",
            timeout=settings.metrics_timeout_s,
        )
    except CommandExitException:
        return started_at, finished_at, 0, {}, f"The script wrote no {METRICS_FILE}"
    except TimeoutException:
        return (
            started_at,
            finished_at,
            0,
            {},
            f"{METRICS_FILE} wasn't read within {settings.metrics_timeout_s} s",
        )
    return (
        started_at,
        finished_at,
        0,
        *_metrics(written.stdout, settings.max_metrics_bytes),
    )


async def execute_experiment(
    sessions: async_sessionmaker[AsyncSession],
    start: Callable[[], Awaitable[AsyncSandbox]],
    settings: ExperimentSettings,
    experiment: ExperimentRead,
    started_by: Author,
    on_output: Callable[[str], None] | None = None,
) -> ExperimentRunRead:
    """Runs the experiment's script in the sandbox start starts, handing on_output
    what it prints as it prints it, and logs the run with the last of its output, its
    metrics and verdict; a run the sandbox fails is logged failed and raises
    ExperimentUnrunnable, and a cancelled one is logged failed before it ends"""
    output = ""

    def printed(chunk: str) -> None:
        nonlocal output
        output = (output + chunk)[-settings.max_output_chars :]
        if on_output is not None:
            on_output(chunk)

    attempted_at = datetime.now(UTC)
    raised: BaseException | None = None
    try:
        started_at, finished_at, exit_code, metrics, error = await _ran(
            await start(), settings, experiment, printed
        )
    except asyncio.CancelledError as cancelled:
        raised = cancelled
        started_at, finished_at = attempted_at, datetime.now(UTC)
        exit_code, metrics, error = -1, {}, "The run was cancelled"
    except Exception as failed:
        structlog.stdlib.get_logger().error(
            "an experiment's sandbox failed", exc_info=failed
        )
        raised = ExperimentUnrunnable(f"The sandbox failed: {type(failed).__name__}")
        started_at, finished_at = attempted_at, datetime.now(UTC)
        exit_code, metrics, error = -1, {}, str(raised)
    if error is None and experiment.metric_name not in metrics:
        error = f"{METRICS_FILE} has no {experiment.metric_name}"
    run = await asyncio.shield(
        create_experiment_run(
            sessions,
            experiment_id=experiment.id,
            started_by=started_by,
            started_at=started_at,
            finished_at=finished_at,
            exit_code=exit_code,
            output=output,
            metrics=metrics,
            verdict=Verdict.failed
            if error is not None
            else Verdict.supported
            if _meets(
                metrics[experiment.metric_name],
                experiment.operator,
                experiment.threshold,
            )
            else Verdict.refuted,
            error=error,
        )
    )
    if raised is not None:
        raise raised
    return run
