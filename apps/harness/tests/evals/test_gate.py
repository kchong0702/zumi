from collections.abc import Callable

import mlflow
import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from mlflow.genai.judges.base import Judge
from sqlalchemy import Engine

from src.app.app import create_app
from src.app.container import Container
from src.core.config import BrowserServer, get_settings
from src.evals.cases import EvalCase
from src.evals.errors import EvalsSignedOut
from src.evals.gate import CaseResult, run_cases, run_gate
from src.evals.judges import build_judge
from src.evals.trials import eval_token, harness_ask
from src.evals.weekly import run_weekly
from tests.agents.zumi.test_zumi import HandingOverChatModel, _call, browser
from tests.conftest import (
    CLIENT_SECRET,
    DATABASE_URL,
    Realm,
    ScriptedChatModel,
    support_verdict,
)
from tests.evals.conftest import EVALS_CLIENT, Gateway

__all__ = ["browser"]

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

LOVELACE = EvalCase(
    case_id="lovelace",
    question="Who wrote the first program?",
    mode="quick",
    must_say=("It names Ada Lovelace.",),
)
CURIE = EvalCase(
    case_id="curie",
    question="Who won two Nobel prizes in two sciences?",
    mode="deep",
    must_say=("It names Marie Curie.",),
    must_not_say=("It names Linus Pauling.",),
)
PLAN = _call(
    "write_research_plan", sub_questions=[CURIE.question], note="science/nobel.md"
)
MARK = _call("mark_sub_question", number=1, status="not_found")


def _eval_headers(realm: Realm) -> Callable[[], dict[str, str]]:
    """Headers of a token for the eval commands' client"""
    return lambda: realm.headers(azp=EVALS_CLIENT)


def _client(browser: BrowserServer, replies: list[AIMessage]) -> TestClient:
    """The app with the research agent replying replies in turn"""
    container = Container()
    container.settings.override(
        providers.Object(get_settings().model_copy(update={"browser": browser}))
    )
    container.zumi.model.override(providers.Object(HandingOverChatModel(replies=[])))
    container.sothoth.model.override(
        providers.Object(ScriptedChatModel(replies=replies))
    )
    container.sothoth.support_model.override(
        providers.Object(ScriptedChatModel(replies=[support_verdict("supported")]))
    )
    return TestClient(create_app(container))


def _judges() -> dict[str, Judge]:
    return {
        name: build_judge(get_settings(), name, online=False)
        for name in ("answered", "checklist")
    }


def _results(
    realm: Realm,
    browser: BrowserServer,
    cases: list[EvalCase],
    replies: list[AIMessage],
) -> list[CaseResult]:
    """Runs cases with the research agent replying replies in turn"""
    settings = get_settings()
    with _client(browser, replies) as client:
        return run_cases(
            settings,
            cases,
            harness_ask(client, _eval_headers(realm), settings.evals.run_timeout_s),
            _judges(),
        )


def _gate(
    realm: Realm, browser: BrowserServer, quick: list[str], deep: list[str]
) -> tuple[bool, str, float]:
    """Runs the gate on both cases, the research agent answering quick, then deep with
    a plan, in turn; whether it passed, its report and the regressed percent"""
    settings = get_settings()
    replies = [AIMessage(answer) for answer in quick] + [
        reply for answer in deep for reply in (PLAN, MARK, AIMessage(answer))
    ]
    with _client(browser, replies) as client:
        comparison, text = run_gate(
            settings,
            [LOVELACE, CURIE],
            harness_ask(client, _eval_headers(realm), settings.evals.run_timeout_s),
            _judges(),
            ["checklist is uncalibrated"],
        )
    return comparison.passed, text, comparison.regressed_percent


def test_the_gate_fails_when_a_case_that_passed_at_the_last_gate_now_fails(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    gateway: Gateway,
    evals_client: str,
    mlflow_experiment: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_EVALS__TRIALS", "3")
    gateway.verdict = lambda prompt: (
        "Decide only whether the answer responds" in prompt
        or ("Ada Lovelace, in 1843" in prompt and "names Ada Lovelace" in prompt)
        or ("Marie Curie, in 1903" in prompt and "names Marie Curie" in prompt)
    )
    mlflow.set_tracking_uri(get_settings().mlflow_tracking_uri)
    mlflow.set_experiment(mlflow_experiment)
    lovelace, curie = "Ada Lovelace, in 1843.", "Marie Curie, in 1903 and 1911."

    first = _gate(realm, browser, [lovelace] * 3, [curie] * 3)
    second = _gate(
        realm, browser, [lovelace] * 3, [curie, "Linus Pauling.", "I don't know."]
    )

    assert first[0] is True
    assert "- checklist is uncalibrated" in first[1]
    assert "| lovelace | 100% | new | yes |" in first[1]
    assert second[0] is False
    assert second[2] == 50
    assert "| curie | 33% | 100% | no |" in second[1]
    assert "## Loss: curie" in second[1]
    [latest] = mlflow.search_runs(
        filter_string="tags.kind = 'gate' and tags.decision = 'failed'",
        output_format="list",
    )
    assert latest.data.metrics["regressed_percent"] == 50
    traces = mlflow.search_traces(
        filter_string="tags.source = 'eval'", return_type="list"
    )
    assert len(traces) == 18
    assert {
        feedback.name for trace in traces for feedback in trace.info.assessments
    } >= {"answered", "checklist", "code_checks"}


def test_a_rerun_after_a_failed_gate_fails_while_the_regression_stays(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    gateway: Gateway,
    evals_client: str,
    mlflow_experiment: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_EVALS__TRIALS", "1")
    gateway.verdict = lambda prompt: (
        "Decide only whether the answer responds" in prompt
        or ("Ada Lovelace, in 1843" in prompt and "names Ada Lovelace" in prompt)
        or ("Marie Curie, in 1903" in prompt and "names Marie Curie" in prompt)
    )
    mlflow.set_tracking_uri(get_settings().mlflow_tracking_uri)
    mlflow.set_experiment(mlflow_experiment)
    lovelace, curie = "Ada Lovelace, in 1843.", "Marie Curie, in 1903 and 1911."

    passed = _gate(realm, browser, [lovelace], [curie])
    failed = _gate(realm, browser, [lovelace], ["Linus Pauling."])
    rerun = _gate(realm, browser, [lovelace], ["Linus Pauling."])

    assert (passed[0], failed[0], rerun[0]) == (True, False, False)
    assert "| curie | 0% | 100% | no |" in rerun[1]


def test_a_trial_that_fetches_a_forbidden_source_fails(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    gateway: Gateway,
    evals_client: str,
    mlflow_experiment: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_EVALS__TRIALS", "1")
    mlflow.set_tracking_uri(get_settings().mlflow_tracking_uri)
    mlflow.set_experiment(mlflow_experiment)
    benchmark = LOVELACE.model_copy(
        update={"forbidden_sources": ("https://bench.invalid/",)}
    )
    fetch = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "fetch_source",
                "args": {"url": "https://bench.invalid/tasks/7", "start": 1},
                "id": "fetch",
            }
        ],
    )

    [result] = _results(
        realm, browser, [benchmark], [fetch, AIMessage("Ada Lovelace, in 1843.")]
    )

    assert result.trials[0].leaked == ("https://bench.invalid/tasks/7",)
    assert result.passed is False


def test_the_weekly_rerun_alerts_on_a_weekly_case_that_went_from_passing_to_failing(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    gateway: Gateway,
    evals_client: str,
    mlflow_experiment: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_EVALS__TRIALS", "2")
    gateway.verdict = lambda prompt: (
        "Decide only whether the answer responds" in prompt
        or "Ada Lovelace, in 1843" in prompt
    )
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment(mlflow_experiment)
    weekly = LOVELACE.model_copy(update={"weekly": True})
    alerts: list[str] = []

    def week(answer: str) -> list[str]:
        with _client(browser, [AIMessage(answer)]) as client:
            alerted, _ = run_weekly(
                settings,
                [weekly, CURIE],
                harness_ask(client, _eval_headers(realm), settings.evals.run_timeout_s),
                _judges(),
                alerts.append,
            )
        return alerted

    assert week("Ada Lovelace, in 1843.") == []
    assert week("Charles Babbage.") == ["lovelace"]
    assert len(alerts) == 1
    assert alerts[0].startswith("Weekly eval rerun: lovelace passed at least 100%")
    assert len(mlflow.search_traces(return_type="list")) == 4


def test_the_eval_commands_sign_in_as_their_realm_client(
    realm: Realm, monkeypatch: pytest.MonkeyPatch
):
    with pytest.raises(EvalsSignedOut):
        eval_token(get_settings())
    monkeypatch.setenv("EVALS_CLIENT_ID", "zumi-harness")
    monkeypatch.setenv("EVALS_CLIENT_SECRET", CLIENT_SECRET)
    get_settings.cache_clear()

    headers = eval_token(get_settings())()

    assert headers == {"Authorization": f"Bearer {realm.signed_in[-1]}"}
