import re
import shlex
from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4

from deepagents.backends.protocol import SandboxBackendProtocol
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import ExperimentSettings
from src.infrastructure.experiments.code import METRICS_FILE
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

_METRIC = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
"""A metric's name, which a citation such as [run_12:accuracy] can name"""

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
    named = next((name for name in metrics if not _METRIC.fullmatch(name)), None)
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
    sandbox: SandboxBackendProtocol,
    settings: ExperimentSettings,
    declaration: Declaration,
    started_by: ExperimentAuthor,
    run_id: str | None,
    scope_id: str | None,
) -> ExperimentRun:
    """Runs the declaration's script on its files in a folder of their own in the
    sandbox, reads the metrics.json it writes and logs the run with its output,
    metrics and verdict; raises ExperimentUnrunnable when the sandbox won't take the
    files"""
    folder = f"/tmp/zumi-experiments/{uuid4().hex}"
    uploaded = await sandbox.aupload_files(
        [
            (f"{folder}/{path}", text.encode())
            for path, text in declaration.files.items()
        ]
    )
    if any(upload.error for upload in uploaded):
        raise ExperimentUnrunnable("The sandbox could not take the code")
    started_at = datetime.now(UTC)
    ran = await sandbox.aexecute(
        f"cd {folder} && python {shlex.quote(declaration.script)}",
        timeout=settings.timeout_s,
    )
    finished_at = datetime.now(UTC)
    exit_code = -1 if ran.exit_code is None else ran.exit_code
    metrics: dict[str, float] = {}
    error = None
    if exit_code != 0:
        error = f"The script exited with code {exit_code}"
    else:
        written = await sandbox.aexecute(
            f"cd {folder} && head -c {settings.max_metrics_bytes + 1} {METRICS_FILE}"
        )
        metrics, error = (
            ({}, f"The script wrote no {METRICS_FILE}")
            if written.exit_code != 0
            else _metrics(written.output, settings.max_metrics_bytes)
        )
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
            output=ran.output[-settings.max_output_chars :],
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
