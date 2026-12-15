import argparse
import asyncio
from pathlib import Path

import mlflow

from src.clients.llm_providers import llm_provider
from src.core.config import get_settings
from src.evals.cases import draft_grid, read_cases, seed_cases
from src.evals.judges import stop_judges, sync_judges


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
    else:
        print(f"seeded {seed_cases(settings, read_cases(args.file))} cases")


if __name__ == "__main__":
    main()
