import argparse
import asyncio
import sys
from pathlib import Path

import httpx
import mlflow

from src.clients.llm_providers import llm_provider
from src.core.config import get_settings
from src.evals.calibration import calibrate, calibration
from src.evals.cases import draft_grid, load_cases, read_cases, seed_cases
from src.evals.gate import run_gate
from src.evals.judges import build_judge, stop_judges, sync_judges
from src.evals.trials import eval_token, harness_ask
from src.evals.weekly import discord_alert, run_weekly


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
    for name, does in (
        ("gate", "Run the release gate; exits 1 when it fails"),
        ("weekly", "Rerun the weekly cases; exits 1 when it alerts"),
    ):
        command = commands.add_parser(name, help=does)
        command.add_argument("--report", type=Path, help="Also write the report here")
    args = parser.parse_args()
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment(settings.evals.experiment)
    if args.command == "draft":
        cases = asyncio.run(
            draft_grid(
                lambda: llm_provider(
                    settings.evals.draft_family,
                    settings.evals.draft_model,
                    reasoning_effort="low",
                    max_tokens=settings.evals.draft_max_tokens,
                    gateway_url=settings.gateway_url,
                    gateway_key=settings.gateway_key,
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
        judge.name: calibration(settings, judge.name)
        for judge in settings.judges
        if judge.agent is None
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
    with httpx.Client(base_url=str(settings.evals.harness_url)) as client:
        ask = harness_ask(client, eval_token(settings), settings.evals.run_timeout_s)
        if args.command == "gate":
            comparison, text = run_gate(
                settings, load_cases(settings), ask, judged, notes
            )
            passed = comparison.passed
        else:
            webhook = settings.evals_discord_webhook_url
            alerted, text = run_weekly(
                settings,
                load_cases(settings),
                ask,
                judged,
                print if webhook is None else discord_alert(webhook),
            )
            passed = not alerted
    print(text)
    if args.report:
        args.report.write_text(text)
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
