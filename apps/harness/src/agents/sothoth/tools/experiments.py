from functools import partial, update_wrapper
from uuid import UUID

import structlog
from langchain.agents.middleware import ToolCallRequest
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, SecretStr, create_model
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from z0_guardrail import AGENT_TRUST, Origin

from src.clients.sandbox import BillSandbox, open_sandbox
from src.core.config import ExperimentSettings, SandboxSettings, WikiSettings
from src.features.experiments.enums import Comparison
from src.features.experiments.repository import create_experiment, get_experiment
from src.features.sources.repository import get_run_user_id
from src.infrastructure.experiments import (
    EXPERIMENTS,
    METRIC_PATTERN,
    NAME_PATTERN,
    ExperimentSlots,
    ExperimentUnrunnable,
    checked_code,
    code_sha256,
    execute_experiment,
    experiment_card,
    write_code,
)
from src.infrastructure.wiki import Checkout, last_author
from src.shared.author.enums import Author

EXPERIMENT_TOOLS = frozenset({"declare_experiment", "run_experiment"})
"""The research agent's experiment tools"""


def experiment_error(error: Exception, request: ToolCallRequest) -> str:
    """Logs an unexpected experiment tool failure and answers with only its type"""
    structlog.stdlib.get_logger().warning(
        "an experiment tool failed", tool=request.tool_call["name"], exc_info=error
    )
    return f"{request.tool_call['name']} failed: {type(error).__name__}"


async def _declare_experiment(
    sessions: async_sessionmaker[AsyncSession],
    settings: ExperimentSettings,
    wiki: WikiSettings,
    checkout: Checkout | None,
    run_id: UUID,
    name: str,
    hypothesis: str,
    metric_name: str,
    operator: Comparison,
    threshold: float,
    script_path: str,
    files: dict[str, str],
) -> str:
    """Declares an experiment before it runs: the claim it tests, the prediction that
    decides its verdict, and its code, saved in the user's wiki"""
    try:
        checked_code(script_path, files, settings.max_code_bytes)
    except ExperimentUnrunnable as error:
        raise ToolException(str(error)) from error
    folder = f"{EXPERIMENTS}/{name}"
    if checkout is not None and await last_author(wiki, checkout, folder) not in (
        None,
        wiki.author_email,
    ):
        raise ToolException(
            f"The user edited {folder}, so its code is theirs: declare your "
            "experiment under another name"
        )
    experiment = await create_experiment(
        sessions,
        user_id=await get_run_user_id(sessions, run_id),
        name=name,
        hypothesis=hypothesis,
        metric_name=metric_name,
        operator=operator,
        threshold=threshold,
        script_path=script_path,
        files=files,
        code_sha256=code_sha256(script_path, files),
        author=Author.agent,
        run_id=run_id,
    )
    if checkout is not None:
        write_code(checkout.path, name, files)
    return (
        f"Declared {name} as experiment {experiment.id}. Run it with "
        f"run_experiment and experiment_id {experiment.id}. To change its code, "
        "declare it again."
    )


def declare_experiment_tool(
    sessions: async_sessionmaker[AsyncSession],
    settings: ExperimentSettings,
    wiki: WikiSettings,
    checkout: Checkout | None,
    run_id: UUID,
) -> BaseTool:
    """declare_experiment, which records the run's experiments and writes their code
    into checkout's experiments folder when there is one"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_declare_experiment, sessions, settings, wiki, checkout, run_id),
            _declare_experiment,
        ),
        name="declare_experiment",
        args_schema=create_model(
            "DeclareExperimentArgs",
            __config__=ConfigDict(extra="forbid"),
            name=(
                str,
                Field(
                    pattern=NAME_PATTERN,
                    description="The experiment's name, its folder under experiments/",
                ),
            ),
            hypothesis=(
                str,
                Field(min_length=1, description="The claim it tests, in one sentence"),
            ),
            metric_name=(
                str,
                Field(
                    pattern=METRIC_PATTERN,
                    description="The metric in metrics.json that decides the verdict",
                ),
            ),
            operator=(
                Comparison,
                Field(description="How the metric must compare with threshold"),
            ),
            threshold=(float, Field(description="The number the metric is held to")),
            script_path=(
                str,
                Field(description="The Python file in files that runs it"),
            ),
            files=(
                dict[str, str],
                Field(description="Every file of its code, by path in its folder"),
            ),
        ),
        handle_tool_error=True,
    )


async def _run_experiment(
    sessions: async_sessionmaker[AsyncSession],
    settings: ExperimentSettings,
    sandbox: SandboxSettings,
    e2b_api_key: SecretStr,
    slots: ExperimentSlots,
    run_id: UUID,
    bill: BillSandbox,
    experiment_id: int,
) -> str:
    """Runs a declared experiment's code in a sandbox of its own, while slots has room
    for it, its user and its run, and logs its output, metrics and verdict; the user
    sees the result as a card"""
    found = await get_experiment(sessions, experiment_id)
    if found is None or found.run_id != run_id:
        raise ToolException(
            f"No experiment {experiment_id} in this turn: declare the experiment "
            "with declare_experiment first"
        )
    try:
        with slots.held(found.user_id, run_id):
            async with open_sandbox(
                sandbox, sandbox.template, e2b_api_key, run_id, bill
            ) as opened:
                run = await execute_experiment(
                    sessions,
                    opened.start,
                    settings,
                    found,
                    Author.agent,
                )
    except ExperimentUnrunnable as error:
        raise ToolException(str(error)) from error
    card = experiment_card(run)
    await adispatch_custom_event(
        "experiment", card.model_dump(mode="json", by_alias=True)
    )
    return (
        f"{card.run} of {found.name}: {run.verdict}"
        + (f" ({run.error})" if run.error else "")
        + ". The user sees it as a card."
        + "".join(
            f"\n- {metric} = {value}, cited as [{card.run}:{metric}]"
            for metric, value in card.result.items()
        )
        + "\n"
        + AGENT_TRUST.wrap_untrusted("run_experiment", run.output, Origin.OUTSIDE)
    )


def run_experiment_tool(
    sessions: async_sessionmaker[AsyncSession],
    settings: ExperimentSettings,
    sandbox: SandboxSettings,
    e2b_api_key: SecretStr,
    slots: ExperimentSlots,
    run_id: UUID,
    bill: BillSandbox,
) -> BaseTool:
    """run_experiment, which runs each of the run's declared experiments in a sandbox
    of its own while slots has room for it"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(
                _run_experiment,
                sessions,
                settings,
                sandbox,
                e2b_api_key,
                slots,
                run_id,
                bill,
            ),
            _run_experiment,
        ),
        name="run_experiment",
        args_schema=create_model(
            "RunExperimentArgs",
            __config__=ConfigDict(extra="forbid"),
            experiment_id=(
                int,
                Field(description="The id declare_experiment gave the experiment"),
            ),
        ),
        handle_tool_error=True,
    )
