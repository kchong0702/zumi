import argparse
import asyncio
import statistics
import sys
from pathlib import Path

import uvicorn

from evals.memory.meter import TokenMeter
from evals.memory.runner import (
    Judge,
    LongMemEvalScore,
    Outcome,
    run_longmemeval,
    run_scenario,
)
from evals.memory.scenarios import load_scenarios
from evals.memory.stores import (
    EvalStore,
    HindsightEvalStore,
    MemosEvalStore,
    hindsight_extraction,
)
from src.agents.memory import retain_mission
from src.clients.hindsight import HindsightMemory
from src.clients.llm_providers import llm_provider
from src.core.config import get_settings


def _arguments() -> argparse.Namespace:
    """The command line's arguments"""
    settings = get_settings()
    parser = argparse.ArgumentParser(
        prog="python -m evals.memory", description="Scores a memory store"
    )
    parser.add_argument("--store", choices=["hindsight", "memos"], required=True)
    parser.add_argument("--url", required=True, help="the store's API")
    parser.add_argument(
        "--scenarios", type=Path, default=Path(__file__).with_name("scenarios.yaml")
    )
    parser.add_argument(
        "--longmemeval", type=Path, help="a LongMemEval JSON file, such as the oracle"
    )
    parser.add_argument("--longmemeval-limit", type=int, default=20)
    parser.add_argument(
        "--model",
        default=settings.models.get("glm", ("",))[0],
        help="the gateway model that answers and judges",
    )
    parser.add_argument("--timeout-s", type=float, default=settings.memory.timeout_s)
    parser.add_argument("--top-k", type=int, default=10, help="MemOS's results")
    parser.add_argument(
        "--meter-port",
        type=int,
        help="counts the tokens of model calls the store sends to this port",
    )
    return parser.parse_args()


def _store(arguments: argparse.Namespace) -> EvalStore:
    """The store the arguments name"""
    if arguments.store == "memos":
        return MemosEvalStore(arguments.url, arguments.timeout_s, arguments.top_k)
    return HindsightEvalStore(
        HindsightMemory(
            arguments.url,
            get_settings().memory.model_copy(
                update={"timeout_s": arguments.timeout_s, "retain_async": False}
            ),
            retain_mission(),
        ),
        arguments.url,
    )


def _ms(seconds: list[float]) -> str:
    """The median and slowest of the times, in milliseconds"""
    if not seconds:
        return "none"
    return f"median {statistics.median(seconds) * 1000:.0f} ms, slowest {max(seconds) * 1000:.0f} ms"


def _report(
    arguments: argparse.Namespace,
    outcomes: list[Outcome],
    judged: bool,
    meter: TokenMeter | None,
    longmemeval: LongMemEvalScore | None,
    extraction: str | None,
) -> str:
    """The eval's results as Markdown"""
    lines = [
        f"# Memory eval: {arguments.store}",
        "",
        *(
            []
            if extraction is None
            else [
                f"Hindsight's retain extraction mode: {extraction}"
                + (
                    ", so it ran with no model and kept each message as written."
                    if extraction == "chunks"
                    else ", so its model extracted what each retain keeps."
                ),
                "",
            ]
        ),
        "| Scenario | Kind | Checks | Missing | Leaked | Judged correct | Recalled |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for outcome in outcomes:
        lines.append(
            f"| {outcome.scenario.name} | {outcome.scenario.kind} "
            f"| {'pass' if outcome.passed else 'FAIL'} "
            f"| {', '.join(outcome.missing)} | {', '.join(outcome.leaked)} "
            f"| {'' if outcome.correct is None else outcome.correct} "
            f"| {len(outcome.recalled)} |"
        )
    scored = [outcome for outcome in outcomes if outcome.correct is not None]
    lines += [
        "",
        f"- Checks: {sum(o.passed for o in outcomes)} of {len(outcomes)} scenarios pass.",
        f"- Accuracy: {sum(bool(o.correct) for o in scored)} of {len(scored)} judged correct."
        if judged
        else "- Accuracy: skipped, because AIGW_BASE_URL and AIGW_API_KEY are not set.",
        f"- Retain latency: {_ms([s for o in outcomes for s in o.retain_s])}.",
        f"- Recall latency: {_ms([s for o in outcomes for s in o.recall_s])}.",
        f"- Kept from low-value chats: {sum(len(o.recalled) for o in outcomes if o.scenario.kind == 'low_value')} memories recalled.",
        f"- Store's model tokens: {meter.input_tokens} in, {meter.output_tokens} out, over {meter.calls} calls."
        if meter is not None
        else "- Store's model tokens: not measured, because --meter-port or AIGW_BASE_URL is not set.",
    ]
    if longmemeval is not None:
        lines += [
            "",
            "| LongMemEval question type | Correct | Asked |",
            "| --- | --- | --- |",
        ]
        lines += [
            f"| {kind} | {longmemeval.correct.get(kind, 0)} | {asked} |"
            for kind, asked in sorted(longmemeval.asked.items())
        ]
        lines += [
            "",
            f"- LongMemEval retain latency: {_ms(longmemeval.retain_s)}.",
            f"- LongMemEval recall latency: {_ms(longmemeval.recall_s)}.",
        ]
    elif arguments.longmemeval is None:
        lines.append("- LongMemEval: skipped, because --longmemeval is not set.")
    else:
        lines.append(
            "- LongMemEval: skipped, because AIGW_BASE_URL and AIGW_API_KEY are not set."
        )
    return "\n".join(lines)


async def _main() -> int:
    """Runs the scenarios, and LongMemEval when given, prints the report and returns 1
    when a check fails"""
    arguments = _arguments()
    settings = get_settings()
    store = _store(arguments)
    extraction = (
        await hindsight_extraction(arguments.url)
        if arguments.store == "hindsight"
        else None
    )
    judge = (
        None
        if settings.gateway_url is None or settings.gateway_key is None
        else Judge(
            llm_provider(
                "glm",
                arguments.model,
                reasoning_effort=settings.reasoning_effort,
                gateway_url=settings.gateway_url,
                gateway_key=settings.gateway_key,
            )
        )
    )
    meter, server = None, None
    if arguments.meter_port is not None and settings.gateway_url is not None:
        meter = TokenMeter(str(settings.gateway_url), arguments.timeout_s)
        server = uvicorn.Server(
            uvicorn.Config(
                meter, port=arguments.meter_port, lifespan="off", log_level="warning"
            )
        )
    serving = None if server is None else asyncio.create_task(server.serve())
    outcomes = [
        await run_scenario(store, scenario, judge)
        for scenario in load_scenarios(arguments.scenarios)
    ]
    longmemeval = (
        None
        if arguments.longmemeval is None or judge is None
        else await run_longmemeval(
            store, arguments.longmemeval, arguments.longmemeval_limit, judge
        )
    )
    if server is not None and serving is not None:
        server.should_exit = True
        await serving
    print(
        _report(arguments, outcomes, judge is not None, meter, longmemeval, extraction)
    )
    return 0 if all(outcome.passed for outcome in outcomes) else 1


sys.exit(asyncio.run(_main()))
