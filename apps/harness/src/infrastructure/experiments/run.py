import asyncio
import re
import shlex
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4

from e2b import AsyncSandbox, CommandExitException, SandboxException
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import ExperimentSettings
from src.infrastructure.experiments.code import METRIC_PATTERN, METRICS_FILE
from src.infrastructure.experiments.errors import ExperimentUnrunnable
from src.infrastructure.persistence import (
    Comparison,
    Declaration,
    ExperimentAuthor,
    ExperimentRun,
    NewExperimentRun,
    Verdict,
    create_experiment_run,
)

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
    named = next((name for name in metrics if not re.match(METRIC_PATTERN, name)), None)
    if named is not None:
        return {}, f"{METRICS_FILE} names {named!r}: use letters, digits and _"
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


async def run_declaration(
    engine: AsyncEngine,
    sandbox: AsyncSandbox,
    settings: ExperimentSettings,
    declaration: Declaration,
    started_by: ExperimentAuthor,
    run_id: str | None,
    scope_id: str | None,
    on_output: Callable[[str], None] | None = None,
) -> ExperimentRun:
    """Runs the declaration's script on its files in a folder of their own in the
    sandbox, handing on_output what it prints as it prints it, reads the metrics.json
    it writes and logs the run with the last of its output, its metrics and verdict;
    raises ExperimentUnrunnable when the sandbox won't take the files"""
    folder = f"/tmp/zumi-experiments/{uuid4().hex}"
    try:
        for path, text in declaration.files.items():
            await sandbox.files.write(f"{folder}/{path}", text.encode())
    except SandboxException as error:
        raise ExperimentUnrunnable("The sandbox could not take the code") from error
    output = ""

    def printed(chunk: str) -> None:
        nonlocal output
        output = (output + chunk)[-settings.max_output_chars :]
        if on_output is not None:
            on_output(chunk)

    metrics: dict[str, float] = {}
    error = None
    started_at = datetime.now(UTC)
    try:
        async with asyncio.timeout(settings.timeout_s):
            ran = await sandbox.commands.run(
                f"cd {folder} && python {shlex.quote(declaration.script)}",
                on_stdout=printed,
                on_stderr=printed,
                timeout=0,
                retain_output=False,
            )
        exit_code = ran.exit_code
    except CommandExitException as exited:
        exit_code = exited.exit_code
    except TimeoutError:
        exit_code, error = -1, f"The script ran longer than {settings.timeout_s} s"
    finished_at = datetime.now(UTC)
    if error is None and exit_code != 0:
        error = f"The script exited with code {exit_code}"
    if error is None:
        try:
            written = await sandbox.commands.run(
                f"cd {folder} && head -c {settings.max_metrics_bytes + 1} {METRICS_FILE}"
            )
            metrics, error = _metrics(written.stdout, settings.max_metrics_bytes)
        except CommandExitException:
            error = f"The script wrote no {METRICS_FILE}"
    if error is None and declaration.metric not in metrics:
        error = f"{METRICS_FILE} has no {declaration.metric}"
    return await create_experiment_run(
        engine,
        NewExperimentRun(
            declaration_id=declaration.id,
            run_id=run_id,
            scope_id=scope_id,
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
                metrics[declaration.metric],
                declaration.comparison,
                declaration.threshold,
            )
            else Verdict.refuted,
            error=error,
        ),
    )
