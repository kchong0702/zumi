from collections.abc import Callable, Mapping, Sequence

import httpx
import mlflow
from mlflow.genai.judges.base import Judge
from pydantic import SecretStr

from src.core.config import Settings
from src.evals.cases import EvalCase
from src.evals.gate import previous_results, run_cases
from src.evals.trials import Ask

Alert = Callable[[str], None]
"""Tells the developer something, such as in a Discord channel"""


def discord_alert(webhook_url: SecretStr) -> Alert:
    """Posts each alert to the Discord channel of webhook_url"""

    def alert(text: str) -> None:
        httpx.post(
            webhook_url.get_secret_value(), json={"content": text}
        ).raise_for_status()

    return alert


def run_weekly(
    settings: Settings,
    cases: Sequence[EvalCase],
    ask: Ask,
    judges: Mapping[str, Judge],
    alert: Alert,
) -> tuple[list[str], str]:
    """Reruns the weekly cases, records them as a weekly MLflow run and alerts on each
    case that passed at least [evals] weekly_passed_percent of its trials at the last
    weekly run and now passes at most weekly_failed_percent; the alerted cases and the
    report"""
    evals = settings.evals
    previous = previous_results("tags.kind = 'weekly'")
    before = previous[1] if previous else {}
    with mlflow.start_run(tags={"kind": "weekly"}) as run:
        results = run_cases(
            settings, [case for case in cases if case.weekly], ask, judges
        )
        alerted = [
            result.case_id
            for result in results
            if result.case_id in before
            and before[result.case_id].pass_percent >= evals.weekly_passed_percent
            and result.pass_percent <= evals.weekly_failed_percent
        ]
        text = "\n".join(
            [
                f"# Weekly eval rerun: {len(alerted)} alerts",
                "",
                "| Case | Trials passed | Last week |",
                "| --- | --- | --- |",
                *(
                    f"| {result.case_id} | {result.pass_percent:.0f}% | "
                    + (
                        f"{before[result.case_id].pass_percent:.0f}%"
                        if result.case_id in before
                        else "new"
                    )
                    + " |"
                    for result in results
                ),
            ]
        )
        mlflow.log_dict(
            {result.case_id: result.model_dump(mode="json") for result in results},
            "cases.json",
        )
        mlflow.log_text(text, "report.md")
        mlflow.log_metric("alerts", len(alerted))
    if alerted:
        alert(
            f"Weekly eval rerun: {', '.join(alerted)} passed at least "
            f"{evals.weekly_passed_percent:.0f}% of their trials last week and "
            f"{evals.weekly_failed_percent:.0f}% or fewer now. MLflow run "
            f"{run.info.run_id} in experiment {evals.experiment}."
        )
    return alerted, text + "\n"
