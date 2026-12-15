from collections.abc import Mapping, Sequence

import mlflow
from mlflow.genai.judges.base import Judge
from pydantic import BaseModel, ConfigDict

from src.core.config import Settings
from src.evals.cases import EvalCase
from src.evals.trials import Ask, Trial, run_trial


class CaseResult(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    case_id: str
    """The case"""

    question: str
    """What the case asks"""

    trials: tuple[Trial, ...]
    """Each time the case was asked"""

    pass_percent: float
    """Percent of the trials that passed"""

    passed: bool
    """Whether at least [evals] case_pass_percent of the trials passed"""


class Comparison(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    previous_run_id: str | None
    """The MLflow run of the last passed gate, if there was one"""

    regressed: tuple[str, ...]
    """Cases that passed at the last passed gate and fail now"""

    regressed_percent: float
    """Percent of the cases that passed at the last passed gate that fail now"""

    passed: bool
    """Whether regressed_percent is at most [evals] gate_max_regressed_percent"""

    wins: tuple[str, ...]
    """Cases whose trials pass more often than at the last passed gate"""

    losses: tuple[str, ...]
    """Cases whose trials pass less often than at the last passed gate"""

    ties: tuple[str, ...]
    """Cases whose trials pass as often as at the last passed gate, or that are
    new"""


def run_cases(
    settings: Settings,
    cases: Sequence[EvalCase],
    ask: Ask,
    judges: Mapping[str, Judge],
) -> list[CaseResult]:
    """Asks each case [evals] trials times and says which cases passed"""
    evals = settings.evals
    results: list[CaseResult] = []
    for case in cases:
        trials = tuple(
            run_trial(case, ask, judges, evals.trace_wait_s)
            for _ in range(evals.trials)
        )
        pass_percent = 100 * sum(trial.passed for trial in trials) / len(trials)
        results.append(
            CaseResult(
                case_id=case.case_id,
                question=case.question,
                trials=trials,
                pass_percent=pass_percent,
                passed=pass_percent >= evals.case_pass_percent,
            )
        )
    return results


def previous_results(tags: str) -> tuple[str, dict[str, CaseResult]] | None:
    """The last finished MLflow run in the current experiment whose tags match the
    MLflow filter tags, and its case results, if there is one"""
    found = mlflow.search_runs(
        filter_string=f"{tags} and attributes.status = 'FINISHED'",
        order_by=["attributes.start_time DESC"],
        max_results=1,
        output_format="list",
    )
    if not found:
        return None
    run = found[0]
    cases = mlflow.artifacts.load_dict(f"{run.info.artifact_uri}/cases.json")
    return run.info.run_id, {
        case_id: CaseResult.model_validate(result) for case_id, result in cases.items()
    }


def compare(
    settings: Settings,
    results: Sequence[CaseResult],
    previous: tuple[str, Mapping[str, CaseResult]] | None,
) -> Comparison:
    """How results compare with the previous gate's, and whether the gate passes"""
    before = previous[1] if previous else {}
    passing = [result.case_id for result in before.values() if result.passed]
    now = {result.case_id: result for result in results}
    regressed = tuple(
        case_id for case_id in passing if case_id in now and not now[case_id].passed
    )
    regressed_percent = 100 * len(regressed) / len(passing) if passing else 0.0
    change = {
        result.case_id: result.pass_percent - before[result.case_id].pass_percent
        if result.case_id in before
        else 0.0
        for result in results
    }
    return Comparison(
        previous_run_id=previous[0] if previous else None,
        regressed=regressed,
        regressed_percent=regressed_percent,
        passed=regressed_percent <= settings.evals.gate_max_regressed_percent,
        wins=tuple(case_id for case_id, delta in change.items() if delta > 0),
        losses=tuple(case_id for case_id, delta in change.items() if delta < 0),
        ties=tuple(case_id for case_id, delta in change.items() if delta == 0),
    )


def report(
    results: Sequence[CaseResult],
    comparison: Comparison,
    previous: Mapping[str, CaseResult],
    notes: Sequence[str],
) -> str:
    """The gate's decision, notes, and its side by side with the previous gate, in
    Markdown, with both answers of every loss"""
    lines = [
        f"# Release gate: {'passed' if comparison.passed else 'failed'}",
        "",
        *(f"- {note}" for note in notes),
        *([""] if notes else []),
        (
            f"{len(comparison.regressed)} of the cases that passed at the last "
            f"passed gate fail now ({comparison.regressed_percent:.0f}%): "
            f"{', '.join(comparison.regressed) or 'none'}."
        ),
        "",
        (
            f"Side by side with the last passed gate: {len(comparison.wins)} wins, "
            f"{len(comparison.losses)} losses, {len(comparison.ties)} ties."
        ),
        "",
        "| Case | Trials passed | Last passed gate | Passes |",
        "| --- | --- | --- | --- |",
        *(
            f"| {result.case_id} | {result.pass_percent:.0f}% | "
            f"{f'{previous[result.case_id].pass_percent:.0f}%' if result.case_id in previous else 'new'}"
            f" | {'yes' if result.passed else 'no'} |"
            for result in results
        ),
    ]
    for result in results:
        if result.case_id in comparison.losses:
            lines += [
                "",
                f"## Loss: {result.case_id}",
                "",
                result.question,
                "",
                "Last passed gate's answer:",
                "",
                f"> {previous[result.case_id].trials[0].answer}",
                "",
                "This answer:",
                "",
                f"> {result.trials[0].answer}",
            ]
    return "\n".join(lines) + "\n"


def run_gate(
    settings: Settings,
    cases: Sequence[EvalCase],
    ask: Ask,
    judges: Mapping[str, Judge],
    notes: Sequence[str],
) -> tuple[Comparison, str]:
    """Runs every case, decides the gate against the last passed gate in the current
    experiment and records both as a gate MLflow run; the decision and its report,
    which lists notes first"""
    previous = previous_results("tags.kind = 'gate' and tags.decision = 'passed'")
    with mlflow.start_run(tags={"kind": "gate"}):
        results = run_cases(settings, cases, ask, judges)
        comparison = compare(settings, results, previous)
        text = report(results, comparison, previous[1] if previous else {}, notes)
        mlflow.log_dict(
            {result.case_id: result.model_dump(mode="json") for result in results},
            "cases.json",
        )
        mlflow.log_text(text, "report.md")
        mlflow.log_metrics(
            {
                "regressed_percent": comparison.regressed_percent,
                "cases_passed_percent": 100
                * sum(result.passed for result in results)
                / max(len(results), 1),
            }
        )
        mlflow.set_tag("decision", "passed" if comparison.passed else "failed")
    return comparison, text
