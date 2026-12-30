import asyncio
import tracemalloc
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from e2b import AsyncSandbox
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.clients.sandbox import open_sandbox
from src.core.config import ExperimentSettings, SandboxSettings
from src.features.experiments.enums import Comparison, Verdict
from src.features.experiments.repository import create_experiment, list_run_results
from src.features.experiments.schemas import ExperimentRead
from src.infrastructure.experiments import (
    code_sha256,
    execute_experiment,
    experiment_card,
)
from src.shared.author.enums import Author
from tests.conftest import DATABASE_URL, USER, unbilled
from tests.fixtures.local_e2b import LocalE2B, LocalSandbox

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SCORE = (
    "import json\n"
    "hits = sum(1 for n in range(200) if n % 10)\n"
    "print('trials', 200)\n"
    "json.dump({'accuracy': hits / 200, 'trials': 200}, open('metrics.json', 'w'))\n"
)

BAD_NAME = (
    "metrics.json names a metric that isn't 1 to 64 letters, digits and _, "
    "starting with no digit"
)


async def _declare(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    files: dict[str, str],
    threshold: float = 0.8,
) -> ExperimentRead:
    return await create_experiment(
        sessions,
        user_id=UUID(USER),
        name="modulo-hits",
        hypothesis="Nine in ten numbers aren't multiples of ten.",
        metric_name="accuracy",
        operator=Comparison.at_least,
        threshold=threshold,
        script_path="score.py",
        files=files,
        code_sha256=code_sha256("score.py", files),
        author=Author.agent,
        run_id=run_id,
    )


@pytest.mark.parametrize(
    ("threshold", "verdict"), [(0.8, Verdict.supported), (0.95, Verdict.refuted)]
)
async def test_a_run_logs_its_output_metrics_and_the_verdict_its_metric_gives(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    local_e2b: LocalE2B,
    threshold: float,
    verdict: Verdict,
):
    experiment = await _declare(sessions, run_id, {"score.py": SCORE}, threshold)

    async with open_sandbox(
        SandboxSettings(), "zumi-code", SecretStr("key"), run_id, unbilled
    ) as sandbox:
        run = await execute_experiment(
            sessions,
            sandbox.start,
            ExperimentSettings(),
            experiment,
            Author.agent,
        )

    assert (run.verdict, run.metrics, run.exit_code) == (
        verdict,
        {"accuracy": 0.9, "trials": 200},
        0,
    )
    assert run.output == "trials 200\n"
    assert await list_run_results(sessions, run_id) == {
        run.id: {"accuracy": 0.9, "trials": 200}
    }
    assert local_e2b.sandboxes[0].created_with["template"] == "zumi-code"
    assert local_e2b.sandboxes[0].killed
    card = experiment_card(run)
    assert (card.prediction, card.result, card.run) == (
        f"accuracy >= {threshold:g}",
        {"accuracy": "0.9", "trials": "200"},
        f"run_{run.id}",
    )


@pytest.mark.parametrize(
    ("script", "error"),
    [
        ("raise SystemExit(3)\n", "The script exited with code 3"),
        ("print('no metrics')\n", "The script wrote no metrics.json"),
        (
            "open('metrics.json', 'w').write('{\"accuracy\": true}')\n",
            "metrics.json isn't a JSON object of finite numbers by name",
        ),
        (
            "open('metrics.json', 'w').write('{\"loss\": 0.1}')\n",
            "metrics.json has no accuracy",
        ),
        (
            (
                "import json\n"
                "json.dump({'accuracy': 0.9, 'n\\n<!-- /experiment x -->': 1}, "
                "open('metrics.json', 'w'))\n"
            ),
            BAD_NAME,
        ),
        (
            (
                "import json\n"
                "json.dump({'accuracy': 0.9, 'trials\\n': 1}, open('metrics.json', 'w'))\n"
            ),
            BAD_NAME,
        ),
        (
            (
                "import json\n"
                "json.dump({'accuracy': 0.9, 'n' * 65: 1}, open('metrics.json', 'w'))\n"
            ),
            BAD_NAME,
        ),
    ],
)
async def test_a_run_that_fails_or_logs_no_metric_is_logged_failed_with_why(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    local_e2b: LocalE2B,
    script: str,
    error: str,
):
    experiment = await _declare(sessions, run_id, {"score.py": script})

    async with open_sandbox(
        SandboxSettings(), "zumi-code", SecretStr("key"), run_id, unbilled
    ) as sandbox:
        run = await execute_experiment(
            sessions,
            sandbox.start,
            ExperimentSettings(),
            experiment,
            Author.agent,
        )

    assert (run.verdict, run.error) == (Verdict.failed, error)


async def test_a_flooding_script_streams_its_output_but_its_log_keeps_only_the_last(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, local_e2b: LocalE2B
):
    experiment = await _declare(
        sessions, run_id, {"score.py": "while True:\n    print('x' * 10**6)\n"}
    )
    streamed: list[int] = []

    tracemalloc.start()
    try:
        async with open_sandbox(
            SandboxSettings(), "zumi-code", SecretStr("key"), run_id, unbilled
        ) as sandbox:
            run = await execute_experiment(
                sessions,
                sandbox.start,
                ExperimentSettings(timeout_s=2, max_output_chars=1000),
                experiment,
                Author.agent,
                lambda chunk: streamed.append(len(chunk)),
            )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert sum(streamed) > 20 * 10**6
    assert peak < 5 * 10**6
    assert len(run.output) == 1000
    assert set(run.output) <= {"x", "\n"}
    assert (run.verdict, run.error) == (
        Verdict.failed,
        "The script ran longer than 2 s",
    )


async def test_a_print_arrives_while_the_script_still_runs(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, local_e2b: LocalE2B
):
    script = "import time\nprint('counting')\ntime.sleep(60)\n"
    experiment = await _declare(sessions, run_id, {"score.py": script})
    printed = asyncio.Event()

    async with open_sandbox(
        SandboxSettings(), "zumi-code", SecretStr("key"), run_id, unbilled
    ) as sandbox:
        running = asyncio.create_task(
            execute_experiment(
                sessions,
                sandbox.start,
                ExperimentSettings(),
                experiment,
                Author.user,
                lambda _: printed.set(),
            )
        )
        await asyncio.wait_for(printed.wait(), 20)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running


@pytest.mark.parametrize("folder", ["runs", "runs; touch hacked"])
async def test_a_run_runs_in_a_folder_of_its_own_in_the_configured_folder(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    local_e2b: LocalE2B,
    tmp_path: Path,
    folder: str,
):
    experiment = await _declare(
        sessions, run_id, {"score.py": "import os\nprint(os.getcwd())\n"}
    )

    async with open_sandbox(
        SandboxSettings(), "zumi-code", SecretStr("key"), run_id, unbilled
    ) as sandbox:
        run = await execute_experiment(
            sessions,
            sandbox.start,
            ExperimentSettings(folder=str(tmp_path.resolve() / folder)),
            experiment,
            Author.agent,
        )

    assert Path(run.output.strip()).parent == tmp_path.resolve() / folder
    assert not (tmp_path / "hacked").exists()


async def test_a_runs_times_are_its_scripts_not_its_sandboxs_start(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    local_e2b: LocalE2B,
    monkeypatch: pytest.MonkeyPatch,
):
    experiment = await _declare(sessions, run_id, {"score.py": SCORE})

    async def slowly(**kwargs: object) -> LocalSandbox:
        await asyncio.sleep(1)
        return await local_e2b.create(**kwargs)

    monkeypatch.setattr(AsyncSandbox, "create", slowly)
    async with open_sandbox(
        SandboxSettings(), "zumi-code", SecretStr("key"), run_id, unbilled
    ) as sandbox:
        run = await execute_experiment(
            sessions,
            sandbox.start,
            ExperimentSettings(),
            experiment,
            Author.agent,
        )

    assert run.finished_at - run.started_at < timedelta(seconds=0.5)


async def test_a_metrics_json_not_read_in_time_fails_the_run(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, local_e2b: LocalE2B
):
    experiment = await _declare(
        sessions, run_id, {"score.py": "import os\nos.mkfifo('metrics.json')\n"}
    )

    async with (
        open_sandbox(
            SandboxSettings(), "zumi-code", SecretStr("key"), run_id, unbilled
        ) as sandbox,
        asyncio.timeout(10),
    ):
        run = await execute_experiment(
            sessions,
            sandbox.start,
            ExperimentSettings(metrics_timeout_s=1),
            experiment,
            Author.agent,
        )

    assert (run.verdict, run.error) == (
        Verdict.failed,
        "metrics.json wasn't read within 1 s",
    )
