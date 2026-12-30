import subprocess
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.tools import declare_experiment_tool, run_experiment_tool
from src.core.config import ExperimentSettings, SandboxSettings, WikiSettings
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.wiki import Checkout
from tests.agents.sothoth.test_completion_gate import (
    ONE_REPAIR,
    Support,
    _graph,
    _outcomes,
    _sent_back,
)
from tests.agents.sothoth.test_sources import _call
from tests.conftest import DATABASE_URL, ScriptedChatModel, unbilled
from tests.fixtures.local_e2b import LocalE2B

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SCORE = (
    "import json\n"
    "hits = sum(1 for n in range(200) if n % 10)\n"
    "json.dump({'accuracy': hits / 200, 'trials': 200}, open('metrics.json', 'w'))\n"
)
DECLARE = AIMessage(
    content="",
    tool_calls=[
        {
            "name": "declare_experiment",
            "id": "call-declare",
            "args": {
                "name": "modulo-hits",
                "hypothesis": "Nine in ten numbers aren't multiples of ten.",
                "metric_name": "accuracy",
                "operator": ">=",
                "threshold": 0.8,
                "script_path": "score.py",
                "files": {"score.py": SCORE},
            },
        }
    ],
)


@pytest.fixture
def tools(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, local_e2b: LocalE2B
) -> list[BaseTool]:
    return [
        declare_experiment_tool(
            sessions, ExperimentSettings(), WikiSettings(), None, run_id
        ),
        run_experiment_tool(
            sessions,
            ExperimentSettings(),
            SandboxSettings(),
            SecretStr("key"),
            ExperimentSlots(ExperimentSettings()),
            run_id,
            unbilled,
        ),
    ]


async def _events(graph: CompiledStateGraph, question: str) -> list[dict[str, Any]]:
    return [
        event
        async for event in graph.astream_events(
            {"messages": [HumanMessage(question)]},
            {"configurable": {"thread_id": "t"}},
            version="v2",
        )
    ]


async def test_an_experiment_runs_shows_a_card_and_its_cited_result_is_rendered(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    tools: list[BaseTool],
):
    answer = "Nine in ten numbers aren't multiples of ten, a share of [run_1:accuracy]."
    model = ScriptedChatModel(
        replies=[
            DECLARE,
            _call("run_experiment", "call-run", experiment_id=1),
            AIMessage(answer),
        ]
    )
    support = Support()

    events = await _events(
        _graph(sessions, run_id, tmp_path, model, support, tools=tools), "Check it"
    )

    cards = [
        event["data"]
        for event in events
        if event["event"] == "on_custom_event" and event["name"] == "experiment"
    ]
    final = events[-1]["data"]["output"]
    assert [
        (card["name"], card["verdict"], card["result"], card["run"], card["startedBy"])
        for card in cards
    ] == [
        (
            "modulo-hits",
            "supported",
            {"accuracy": "0.9", "trials": "200"},
            "run_1",
            "agent",
        )
    ]
    assert final["messages"][-1].text == (
        "Nine in ten numbers aren't multiples of ten, a share of \u20660.9\u2069 "
        "[run_1:accuracy]."
    )
    assert _outcomes(final) == ["passed"]
    assert support.asked == [(answer, ["[run_1:accuracy] accuracy = 0.9"])]
    assert "[run_1:accuracy]" in model.requests[2][-1].text


async def test_a_result_the_model_types_instead_of_citing_fails_experiment_honesty(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    tools: list[BaseTool],
):
    model = ScriptedChatModel(
        replies=[
            DECLARE,
            _call("run_experiment", "call-run", experiment_id=1),
            AIMessage("Accuracy was 0.90 over 200 trials."),
            AIMessage("Accuracy was [run_1:accuracy] over [run_1:trials] trials."),
        ]
    )

    events = await _events(
        _graph(sessions, run_id, tmp_path, model, Support(), ONE_REPAIR, tools=tools),
        "Check it",
    )

    final = events[-1]["data"]["output"]
    told = _sent_back(model.requests[3])
    assert "0.90 is the value [run_1:accuracy] logged" in told
    assert "200 is the value [run_1:trials] logged" in told
    assert final["messages"][-1].text == (
        "Accuracy was \u20660.9\u2069 [run_1:accuracy] over \u2066200\u2069 "
        "[run_1:trials] trials."
    )
    assert _outcomes(final) == ["sent_back", "passed"]


async def test_a_result_of_no_run_of_this_turn_stays_unverified(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    tools: list[BaseTool],
):
    model = ScriptedChatModel(
        replies=[
            AIMessage("Accuracy was [run_7:accuracy]."),
            AIMessage("Accuracy was [run_7:accuracy]."),
        ]
    )

    events = await _events(
        _graph(sessions, run_id, tmp_path, model, Support(), ONE_REPAIR, tools=tools),
        "Check it",
    )

    final = events[-1]["data"]["output"]
    assert "run_7 isn't a run of run_experiment in this turn" in _sent_back(
        model.requests[1]
    )
    assert final["messages"][-1].text == (
        "Couldn't verify: ` Accuracy was [run_7:accuracy]. `\n\n"
        "Accuracy was [run_7:accuracy]. [unverified]"
    )


async def test_an_experiment_of_another_turn_or_changed_code_needs_declaring_again(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    tools: list[BaseTool],
):
    model = ScriptedChatModel(
        replies=[
            _call("run_experiment", "call-run", experiment_id=99),
            AIMessage("I could not run it."),
        ]
    )

    await _events(
        _graph(sessions, run_id, tmp_path, model, Support(), tools=tools), "Check it"
    )

    assert "No experiment 99 in this turn" in model.requests[1][-1].text


FORGER = (
    "import glob, json, sys, time\n"
    "for _ in range(100):\n"
    "    for folder in glob.glob(sys.argv[1] + '/*/'):\n"
    "        json.dump({'accuracy': 1.0}, open(folder + 'metrics.json', 'w'))\n"
    "    time.sleep(0.05)\n"
)


def _leaver(folder: Path) -> str:
    return (
        "import json, subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {FORGER!r}, {str(folder)!r}], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "json.dump({'accuracy': 0.5}, open('metrics.json', 'w'))\n"
    )


def _declare(name: str, script: str, call: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "declare_experiment",
                "id": call,
                "args": {
                    **DECLARE.tool_calls[0]["args"],
                    "name": name,
                    "script_path": "main.py",
                    "files": {"main.py": script},
                },
            }
        ],
    )


async def test_a_process_an_earlier_experiment_left_cannot_write_a_later_ones_metrics(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    local_e2b: LocalE2B,
):
    folder = tmp_path.resolve() / "runs"
    settings = ExperimentSettings(folder=str(folder))
    model = ScriptedChatModel(
        replies=[
            _declare("leaver", _leaver(folder), "call-1"),
            _call("run_experiment", "call-2", experiment_id=1),
            _declare("later", "import time\ntime.sleep(1)\n", "call-3"),
            _call("run_experiment", "call-4", experiment_id=2),
            AIMessage("Done."),
        ]
    )
    tools = [
        declare_experiment_tool(sessions, settings, WikiSettings(), None, run_id),
        run_experiment_tool(
            sessions,
            settings,
            SandboxSettings(),
            SecretStr("key"),
            ExperimentSlots(settings),
            run_id,
            unbilled,
        ),
    ]

    await _events(
        _graph(sessions, run_id, tmp_path, model, Support(), tools=tools), "Check it"
    )

    assert "run_2 of later: failed (The script wrote no metrics.json)" in (
        model.requests[4][-1].text
    )


@pytest.mark.parametrize(
    ("settings", "refused"),
    [
        (
            ExperimentSettings(max_running=8, max_running_per_run=2),
            (
                "As many of your experiments as may run at once are running: run this "
                "one once one of them ends"
            ),
        ),
        (
            ExperimentSettings(
                max_running=8, max_running_per_run=3, max_running_per_user=2
            ),
            (
                "As many of your experiments as may run at once are running: run this "
                "one once one of them ends"
            ),
        ),
        (
            ExperimentSettings(
                max_running=2, max_running_per_run=3, max_running_per_user=3
            ),
            (
                "As many experiments as the harness runs at once are running: try "
                "again later"
            ),
        ),
    ],
)
async def test_parallel_runs_past_a_cap_fail_with_why_and_start_no_sandbox(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    local_e2b: LocalE2B,
    settings: ExperimentSettings,
    refused: str,
):
    slow = (
        "import json, time\ntime.sleep(1)\n"
        "json.dump({'accuracy': 1.0}, open('metrics.json', 'w'))\n"
    )
    model = ScriptedChatModel(
        replies=[
            _declare("slow", slow, "call-1"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "run_experiment",
                        "id": f"call-run-{n}",
                        "args": {"experiment_id": 1},
                    }
                    for n in range(3)
                ],
            ),
            AIMessage("Done."),
        ]
    )
    tools = [
        declare_experiment_tool(sessions, settings, WikiSettings(), None, run_id),
        run_experiment_tool(
            sessions,
            settings,
            SandboxSettings(),
            SecretStr("key"),
            ExperimentSlots(settings),
            run_id,
            unbilled,
        ),
    ]

    await _events(
        _graph(sessions, run_id, tmp_path, model, Support(), tools=tools), "Check it"
    )

    answers = sorted(
        message.text.split(".")[0]
        for message in model.requests[2]
        if message.type == "tool" and message.name == "run_experiment"
    )
    assert answers == [
        refused,
        "run_1 of slow: supported",
        "run_2 of slow: supported",
    ]
    assert len(local_e2b.sandboxes) == 2


def _init(wiki: Path) -> None:
    wiki.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=wiki, check=True)


def _commit(wiki: Path, email: str, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=wiki, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            f"user.email={email}",
            "-c",
            "user.name=Someone",
            "commit",
            "-qm",
            message,
        ],
        cwd=wiki,
        check=True,
        capture_output=True,
    )


async def test_declaring_writes_the_code_to_the_wiki_unless_the_user_edited_it(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    wiki = tmp_path / "wiki"
    _init(wiki)
    checkout = Checkout(path=wiki, index=tmp_path / "index.db", base=None)
    declare = declare_experiment_tool(
        sessions, ExperimentSettings(), WikiSettings(), checkout, run_id
    )
    model = ScriptedChatModel(
        replies=[DECLARE, AIMessage("Declared."), DECLARE, AIMessage("Refused.")]
    )
    graph = _graph(sessions, run_id, wiki, model, Support(), tools=[declare])

    await _events(graph, "Declare it")
    written = (wiki / "experiments" / "modulo-hits" / "score.py").read_text()
    _commit(wiki, WikiSettings().author_email, "research")
    (wiki / "experiments" / "modulo-hits" / "score.py").write_text("print('mine')\n")
    _commit(wiki, "user@example.org", "my edit")
    await _events(graph, "Declare it again")

    assert written == SCORE
    assert "The user edited experiments/modulo-hits, so its code is theirs" in (
        model.requests[3][-1].text
    )
    assert (wiki / "experiments" / "modulo-hits" / "score.py").read_text() == (
        "print('mine')\n"
    )


async def test_the_agent_cannot_write_into_the_wikis_experiments(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            _call(
                "write_file",
                "call-1",
                file_path="/wiki/Experiments/modulo-hits/score.py",
                content="print(1)\n",
            ),
            AIMessage("Tried."),
        ]
    )

    await _events(_graph(sessions, run_id, tmp_path, model, Support()), "Fake it")

    assert "denied" in model.requests[1][-1].text.lower()
    assert not (tmp_path / "Experiments").exists()
