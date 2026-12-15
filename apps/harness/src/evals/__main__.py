import argparse
import asyncio
import sys
from pathlib import Path

import httpx
import mlflow

from src.clients.llm_providers import llm_provider
from src.core.config import get_settings
from src.evals.cases import draft_grid, load_cases, read_cases, seed_cases
from src.evals.gate import run_gate
from src.evals.judges import build_judge, stop_judges, sync_judges
from src.evals.trials import client_token, harness_ask
from src.evals.weekly import discord_alert, run_weekly


def main() -> None:
    """Runs the eval command named on the command line against the MLflow server
    MLFLOW_TRACKING_URI names"""
    parser = argparse.ArgumentParser(prog="python -m src.evals")
    commands = parser.add_subparsers(dest="command", required=True)
    judges = commands.add_parser("judges", help="Start or stop the online judges")
    judges.add_argument("action", choices=["sync", "stop"])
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
    weekly = commands.add_parser(
        "weekly", help="Rerun the weekly cases; exits 1 when it alerts"
    )
    weekly.add_argument("--report", type=Path, help="Also write the report here")
    args = parser.parse_args()
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment(settings.evals.experiment)
    if args.command == "judges":
        names = (
            sync_judges(settings) if args.action == "sync" else stop_judges(settings)
        )
        print(f"{args.action}: {', '.join(names) or 'no online judges'}")
    elif args.command == "draft":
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
    elif args.command == "seed":
        print(f"seeded {seed_cases(settings, read_cases(args.file))} cases")
    else:
        judged = {
            judge.name: build_judge(settings, judge.name, online=False)
            for judge in settings.judges
        }
        with httpx.Client(base_url=str(settings.evals.harness_url)) as client:
            ask = harness_ask(
                client, client_token(settings), settings.evals.run_timeout_s
            )
            if args.command == "gate":
                comparison, text = run_gate(settings, load_cases(settings), ask, judged)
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
