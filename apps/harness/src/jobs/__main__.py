import argparse
import asyncio
import sys
from datetime import timedelta

from agent_runtime import AgentRuntime
from dependency_injector import providers

from src.app.container import Container
from src.features.approvals.service import ApprovalService
from src.infrastructure import configure_logging
from src.jobs import (
    check_sources,
    delete_unused_sources,
    release_expired_pauses,
    retry_refreshes,
)


async def _run(command: str) -> bool:
    """Runs the named command on the app's database and says whether nothing failed"""
    container = Container()
    settings = container.settings()
    sessions = container.sessions()
    try:
        if command == "check-sources":
            return await check_sources(sessions, container.research_source_checker())
        if command == "release-expired-pauses":
            async with AgentRuntime.start(container.runtime_settings()) as runtime:
                container.runtime.override(providers.Object(runtime))
                checkpointer = container.checkpointer()
                await release_expired_pauses(
                    runtime,
                    ApprovalService(
                        sessions,
                        container.runner(),
                        lambda: checkpointer,
                        settings.approvals.expires_after,
                    ),
                    settings.approvals.expires_after,
                )
            return True
        if command == "retry-refreshes":
            return await retry_refreshes(
                sessions, settings.source_refresh.max_refresh_retries
            )
        return await delete_unused_sources(
            sessions, timedelta(days=settings.research.uncited_keep_days)
        )
    finally:
        await container.engine().dispose()


def main() -> None:
    """Does the due work of the job named on the command line once; exits 1 when some
    of it failed"""
    parser = argparse.ArgumentParser(prog="python -m src.jobs")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "check-sources", help="Check the cited sources that are due for new text"
    )
    commands.add_parser(
        "retry-refreshes", help="Send the refreshes no run finished again"
    )
    commands.add_parser(
        "release-expired-pauses",
        help="Let the runs queued behind a card nobody answered in time start",
    )
    commands.add_parser(
        "delete-uncited-reads",
        help="Delete old uncited reads, then the sources and snapshots nothing points to",
    )
    args = parser.parse_args()
    configure_logging()
    sys.exit(0 if asyncio.run(_run(args.command)) else 1)


if __name__ == "__main__":
    main()
