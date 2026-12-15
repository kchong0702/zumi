import re

from src.infrastructure.experiments.code import EXPERIMENTS
from src.infrastructure.experiments.types import ExperimentCard
from src.infrastructure.persistence import Declaration, ExperimentRun


def rendered(value: float) -> str:
    """A logged metric as the user sees it: Python's repr of it as a float, the
    shortest form that reads back as the same float, without a whole number's .0"""
    return repr(float(value)).removesuffix(".0")


def _prediction(declaration: Declaration) -> str:
    """What the metric must be for the declaration's hypothesis to hold"""
    return (
        f"{declaration.metric} {declaration.comparison} "
        f"{rendered(declaration.threshold)}"
    )


def experiment_card(run: ExperimentRun) -> ExperimentCard:
    """The card a client shows for an experiment run"""
    declaration = run.declaration
    return ExperimentCard(
        name=declaration.name,
        claim=declaration.hypothesis,
        prediction=_prediction(declaration),
        verdict=run.verdict,
        result={metric: rendered(value) for metric, value in run.metrics.items()},
        run=f"run_{run.id}",
        error=run.error,
        started_by=run.started_by,
        started_at=run.started_at,
        duration_ms=round((run.finished_at - run.started_at).total_seconds() * 1000),
        exit_code=run.exit_code,
        code_path=f"{EXPERIMENTS}/{declaration.name}",
        code_sha256=declaration.code_sha256,
    )


def note_block(run: ExperimentRun) -> str:
    """The run's result as a note shows it, between markers naming the experiment"""
    declaration = run.declaration
    seconds = (run.finished_at - run.started_at).total_seconds()
    result = (
        ">\n> | Metric | Result |\n> | --- | --- |\n"
        + "".join(
            f"> | {metric} | {rendered(value)} [run_{run.id}:{metric}] |\n"
            for metric, value in run.metrics.items()
        )
        if run.metrics
        else f"> **Failed:** {run.error}\n"
    )
    return (
        f"<!-- experiment {declaration.name} -->\n"
        f"> [!experiment] Experiment · {run.verdict}\n"
        f"> **Claim:** {' '.join(declaration.hypothesis.split())}\n"
        f"> **Prediction:** {_prediction(declaration)}\n"
        f"{result}"
        f">\n> run_{run.id} · Python · sandbox · {seconds:.1f} s · code in "
        f"[[{EXPERIMENTS}/{declaration.name}/{declaration.script}]]\n"
        f"<!-- /experiment {declaration.name} -->\n"
    )


def with_note_block(text: str, name: str, block: str | None) -> str:
    """A note's text with the block of the experiment called name replaced by block,
    added at its end when it has none, or taken out when block is None"""
    marked = re.compile(
        rf"<!-- experiment {re.escape(name)} -->\n.*?"
        rf"<!-- /experiment {re.escape(name)} -->\n?",
        re.DOTALL,
    )
    if marked.search(text):
        return marked.sub(lambda _: block or "", text, count=1)
    if block is None:
        return text
    return f"{text.rstrip()}\n\n{block}" if text.strip() else block
