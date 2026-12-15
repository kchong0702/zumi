import argparse

import mlflow

from src.core.config import get_settings
from src.evals.judges import stop_judges, sync_judges


def main() -> None:
    """Runs the eval command named on the command line against the MLflow server
    MLFLOW_TRACKING_URI names"""
    parser = argparse.ArgumentParser(prog="python -m src.evals")
    commands = parser.add_subparsers(dest="command", required=True)
    judges = commands.add_parser("judges", help="Start or stop the online judges")
    judges.add_argument("action", choices=["sync", "stop"])
    args = parser.parse_args()
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment(settings.evals.experiment)
    if args.command == "judges":
        names = (
            sync_judges(settings) if args.action == "sync" else stop_judges(settings)
        )
        print(f"{args.action}: {', '.join(names) or 'no online judges'}")


if __name__ == "__main__":
    main()
