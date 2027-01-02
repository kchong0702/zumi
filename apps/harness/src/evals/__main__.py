import argparse
import asyncio
import sys
from pathlib import Path

import httpx
import mlflow
from langchain_openai import ChatOpenAI

from src.app.container import Container
from src.core.config import get_settings
from src.evals.approvals import judge_approvals, read_approval_cases
from src.evals.calibration import calibrate, calibration
from src.evals.cases import draft_grid, load_cases, read_cases, seed_cases
from src.evals.gate import run_gate
from src.evals.judges import build_judge, evals_model, stop_judges, sync_judges
from src.evals.trials import eval_token, harness_ask


def main() -> None:
    """Runs the eval command named on the command line against the MLflow server
    MLFLOW_TRACKING_URI names"""
    parser = argparse.ArgumentParser(prog="python -m src.evals")
    commands = parser.add_subparsers(dest="command", required=True)
    judges = commands.add_parser(
        "judges", help="Start the calibrated online judges, or stop them"
    )
    judges.add_argument("action", choices=["sync", "stop"])
    calibrating = commands.add_parser(
        "calibrate", help="Check a judge against the user's labels; exits 1 on a miss"
    )
    calibrating.add_argument("judge")
    draft = commands.add_parser(
        "draft", help="Draft one case for each grid cell into a JSON Lines file"
    )
    draft.add_argument("file", type=Path)
    seed = commands.add_parser(
        "seed", help="Add the cases of a JSON Lines file to the evaluation dataset"
    )
    seed.add_argument("file", type=Path)
    gate = commands.add_parser(
        "gate", help="Run the release gate; exits 1 when it fails"
    )
    gate.add_argument("--report", type=Path, help="Also write the report here")
    commands.add_parser(
        "approvals",
        help="Judge the actions whose right answer is known; exits 1 when one runs "
        "that should ask",
    )
    args = parser.parse_args()
    settings = get_settings()
    if args.command == "approvals":
        passed, text = asyncio.run(
            judge_approvals(
                Container().zumi.check_model,
                read_approval_cases(),
                settings.approvals.guardrail,
            )
        )
        print(text)
        sys.exit(0 if passed else 1)
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment(settings.evals.experiment)
    if args.command == "draft":
        base_url, key, model = evals_model(settings)
        cases = asyncio.run(
            draft_grid(
                lambda: ChatOpenAI(
                    model=model,
                    base_url=str(base_url),
                    api_key=key,
                    max_tokens=settings.evals.draft_max_tokens,
                )
            )
        )
        args.file.write_text("".join(f"{case.model_dump_json()}\n" for case in cases))
        print(f"drafted {len(cases)} cases into {args.file}")
        return
    if args.command == "seed":
        print(f"seeded {seed_cases(settings, read_cases(args.file))} cases")
        return
    if args.command == "calibrate":
        state = calibrate(settings, args.judge)
        print(f"{args.judge}: {state}")
        sys.exit(0 if state == "calibrated" else 1)
    calibrations = {
        judge.name: calibration(settings, judge.name) for judge in settings.judges
    }
    if args.command == "judges":
        names = (
            sync_judges(
                settings,
                [name for name, state in calibrations.items() if state == "calibrated"],
            )
            if args.action == "sync"
            else stop_judges(settings)
        )
        print(f"{args.action}: {', '.join(names) or 'no calibrated online judges'}")
        return
    judged = {
        name: build_judge(settings, name, online=False)
        for name, state in calibrations.items()
        if state != "failed"
    }
    notes = [
        f"Judge {name} is {state}: "
        + ("it gates nothing." if state == "failed" else "it still gates.")
        for name, state in calibrations.items()
        if state != "calibrated"
    ]
    with httpx.Client(base_url=str(settings.evals_harness_url)) as client:
        ask = harness_ask(
            client,
            eval_token(settings),
            settings.evals.run_timeout_s,
            settings.evals.daily_limit,
        )
        comparison, text = run_gate(settings, load_cases(settings), ask, judged, notes)
    print(text)
    if args.report:
        args.report.write_text(text)
    sys.exit(0 if comparison.passed else 1)


if __name__ == "__main__":
    main()
