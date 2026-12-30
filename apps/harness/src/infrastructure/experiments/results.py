import re

from src.features.experiments.schemas import ExperimentRead, ExperimentRunRead
from src.infrastructure.experiments.code import EXPERIMENTS
from src.infrastructure.experiments.schemas import ExperimentCard


def rendered(value: float) -> str:
    """A logged metric as the user sees it: Python's repr of it as a float, the
    shortest form that reads back as the same float, without a whole number's .0"""
    return repr(float(value)).removesuffix(".0")


def _prediction(experiment: ExperimentRead) -> str:
    """What the metric must be for the experiment's hypothesis to hold"""
    return (
        f"{experiment.metric_name} {experiment.operator} "
        f"{rendered(experiment.threshold)}"
    )


def experiment_card(run: ExperimentRunRead) -> ExperimentCard:
    """The card a client shows for an experiment run"""
    experiment = run.experiment
    return ExperimentCard(
        name=experiment.name,
        claim=experiment.hypothesis,
        prediction=_prediction(experiment),
        verdict=run.verdict,
        result={metric: rendered(value) for metric, value in run.metrics.items()},
        run=f"run_{run.id}",
        error=run.error,
        started_by=run.started_by,
        started_at=run.started_at,
        duration_ms=round((run.finished_at - run.started_at).total_seconds() * 1000),
        exit_code=run.exit_code,
        code_path=f"{EXPERIMENTS}/{experiment.name}",
        code_sha256=experiment.code_sha256,
    )


def note_block(run: ExperimentRunRead) -> str:
    """The run's result as a note shows it, between markers naming the experiment"""
    experiment = run.experiment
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
        f"<!-- experiment {experiment.name} -->\n"
        f"> [!experiment] Experiment · {run.verdict}\n"
        f"> **Claim:** {' '.join(experiment.hypothesis.split())}\n"
        f"> **Prediction:** {_prediction(experiment)}\n"
        f"{result}"
        f">\n> run_{run.id} · Python · sandbox · {seconds:.1f} s · code in "
        f"[[{EXPERIMENTS}/{experiment.name}/{experiment.script_path}]]\n"
        f"<!-- /experiment {experiment.name} -->\n"
    )


def found_note_block(text: str, name: str) -> re.Match[str] | None:
    """The block of the experiment called name in a note's text, with the blank line
    before it"""
    return re.search(
        rf"(?:(?<=\n)\r?\n)?(?P<block><!-- experiment {re.escape(name)} -->\r?\n.*?"
        rf"<!-- /experiment {re.escape(name)} -->(?:\r?\n)?)",
        text,
        re.DOTALL,
    )


def shown_run(block: str) -> str | None:
    """The run whose result a note's block shows, such as run_12"""
    shown = re.search(r"^> (run_[0-9]+) · ", block, re.MULTILINE)
    return None if shown is None else shown[1]


def with_note_block(text: str, name: str, block: str | None) -> str:
    """A note's text with the block of the experiment called name replaced by block,
    added at its end when it has none, or taken out when block is None"""
    found = found_note_block(text, name)
    if found and block is None:
        return text[: found.start()] + text[found.end() :]
    if found and block is not None:
        return text[: found.start("block")] + block + text[found.end("block") :]
    if block is None:
        return text
    if not text.strip():
        return block
    return f"{text}{'' if text.endswith('\n') else '\n'}\n{block}"
