from functools import partial, update_wrapper

import structlog
from langchain.agents.middleware import ToolCallRequest
from langchain.tools import ToolRuntime
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, SecretStr, create_model
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.sothoth.untrusted import untrusted
from src.clients.sandbox import open_sandbox
from src.core.config import ExperimentSettings, SandboxSettings, WikiSettings
from src.infrastructure.experiments import (
    EXPERIMENTS,
    METRIC_PATTERN,
    NAME_PATTERN,
    ExperimentSlots,
    ExperimentUnrunnable,
    checked_code,
    code_sha256,
    experiment_card,
    run_declaration,
    write_code,
)
from src.infrastructure.persistence import (
    Comparison,
    ExperimentAuthor,
    NewDeclaration,
    create_declaration,
    get_declaration,
    get_run_user_id,
)
from src.infrastructure.wiki import Checkout, last_author

EXPERIMENT_TOOLS = frozenset({"declare_experiment", "run_experiment"})
"""The research agent's experiment tools"""


def experiment_error(error: Exception, request: ToolCallRequest) -> str:
    """Logs an unexpected experiment tool failure and answers with only its type"""
    structlog.stdlib.get_logger().warning(
        "an experiment tool failed", tool=request.tool_call["name"], exc_info=error
    )
    return f"{request.tool_call['name']} failed: {type(error).__name__}"


async def _declare_experiment(
    engine: AsyncEngine,
    settings: ExperimentSettings,
    wiki: WikiSettings,
    checkout: Checkout | None,
    run_id: str,
    name: str,
    hypothesis: str,
    metric: str,
    comparison: Comparison,
    threshold: float,
    script: str,
    files: dict[str, str],
    runtime: ToolRuntime,
) -> str:
    """Declares an experiment before it runs: the claim it tests, the prediction that
    decides its verdict, and its code, saved in the user's wiki"""
    try:
        checked_code(script, files, settings.max_code_bytes)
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
    declaration = await create_declaration(
        engine,
        NewDeclaration(
            user_id=await get_run_user_id(engine, run_id),
            name=name,
            hypothesis=hypothesis,
            metric=metric,
            comparison=comparison,
            threshold=threshold,
            script=script,
            files=files,
            code_sha256=code_sha256(script, files),
            declared_by=ExperimentAuthor.research_agent,
            run_id=run_id,
            scope_id=runtime.state["scope_id"],
        ),
    )
    if checkout is not None:
        write_code(checkout.path, name, files)
    return (
        f"Declared {name} as declaration {declaration.id}. Run it with "
        f"run_experiment and declaration {declaration.id}. To change its code, "
        "declare it again."
    )


def declare_experiment_tool(
    engine: AsyncEngine,
    settings: ExperimentSettings,
    wiki: WikiSettings,
    checkout: Checkout | None,
    run_id: str,
) -> BaseTool:
    """declare_experiment, which records the run's experiments and writes their code
    into checkout's experiments folder when there is one"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_declare_experiment, engine, settings, wiki, checkout, run_id),
            _declare_experiment,
        ),
        name="declare_experiment",
        args_schema=create_model(
            "DeclareExperimentArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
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
            metric=(
                str,
                Field(
                    pattern=METRIC_PATTERN,
                    description="The metric in metrics.json that decides the verdict",
                ),
            ),
            comparison=(
                Comparison,
                Field(description="How the metric must compare with threshold"),
            ),
            threshold=(float, Field(description="The number the metric is held to")),
            script=(
                str,
                Field(description="The Python file in files that runs it"),
            ),
            files=(
                dict[str, str],
                Field(description="Every file of its code, by path in its folder"),
            ),
            runtime=(ToolRuntime, Field(description="The tool call's runtime")),
        ),
        handle_tool_error=True,
    )


async def _run_experiment(
    engine: AsyncEngine,
    settings: ExperimentSettings,
    sandbox: SandboxSettings,
    e2b_api_key: SecretStr,
    slots: ExperimentSlots,
    run_id: str,
    declaration: int,
    runtime: ToolRuntime,
) -> str:
    """Runs a declared experiment's code in a sandbox of its own, while slots has room
    for it, and logs its output, metrics and verdict; the user sees the result as a
    card"""
    found = await get_declaration(engine, declaration)
    if found is None or found.scope_id != runtime.state["scope_id"]:
        raise ToolException(
            f"No declaration {declaration} in this turn: declare the experiment "
            "with declare_experiment first"
        )
    try:
        with slots.held(
            f"research call {found.scope_id}", settings.max_running_per_call
        ):
            async with open_sandbox(
                sandbox, sandbox.template, e2b_api_key, run_id
            ) as opened:
                run = await run_declaration(
                    engine,
                    opened.start,
                    settings,
                    found,
                    ExperimentAuthor.research_agent,
                    run_id,
                    found.scope_id,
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
        + untrusted("run_experiment", run.output)
    )


def run_experiment_tool(
    engine: AsyncEngine,
    settings: ExperimentSettings,
    sandbox: SandboxSettings,
    e2b_api_key: SecretStr,
    slots: ExperimentSlots,
    run_id: str,
) -> BaseTool:
    """run_experiment, which runs each of the run's declared experiments in a sandbox
    of its own, at most max_running_per_call of a research call at once"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(
                _run_experiment,
                engine,
                settings,
                sandbox,
                e2b_api_key,
                slots,
                run_id,
            ),
            _run_experiment,
        ),
        name="run_experiment",
        args_schema=create_model(
            "RunExperimentArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
            declaration=(
                int,
                Field(description="The id declare_experiment gave the declaration"),
            ),
            runtime=(ToolRuntime, Field(description="The tool call's runtime")),
        ),
        handle_tool_error=True,
    )
