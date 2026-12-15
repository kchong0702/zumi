import time
from collections.abc import Callable, Mapping
from uuid import uuid4

import httpx
import mlflow
from mlflow.entities import Trace
from mlflow.genai.judges.base import Judge
from pydantic import BaseModel, ConfigDict

from src.core.config import Settings
from src.evals.cases import EvalCase
from src.evals.errors import EvalsSignedOut, TrialUntraced

Ask = Callable[[EvalCase, str], None]
"""Runs a case's question on the harness as the given run id"""


class Trial(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run_id: str
    """The harness run the trial asked as"""

    trace_id: str
    """The run's MLflow trace, which holds the judges' feedback"""

    answer: str
    """Zumi's answer"""

    answered: bool
    """Whether the answered judge said the answer responds to the question"""

    failed_items: tuple[str, ...]
    """The checklist items the answer fails: a must-say it doesn't say or a
    must-not-say it says"""

    leaked: tuple[str, ...]
    """Addresses the research agent fetched under one of the case's forbidden
    sources"""

    @property
    def passed(self) -> bool:
        """Whether the answer answered, holds its checklist and leaked no forbidden
        source"""
        return self.answered and not self.failed_items and not self.leaked


def client_token(settings: Settings) -> Callable[[], Mapping[str, str]]:
    """An Authorization header with a new access token of the eval client from the
    realm on each call, by the client credentials grant; raises EvalsSignedOut"""
    token_url = settings.evals.token_url
    client_id = settings.evals_client_id
    secret = settings.evals_client_secret
    if token_url is None or client_id is None or secret is None:
        raise EvalsSignedOut

    def headers() -> Mapping[str, str]:
        response = httpx.post(
            str(token_url),
            data={"grant_type": "client_credentials"},
            auth=(client_id, secret.get_secret_value()),
        )
        response.raise_for_status()
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    return headers


def harness_ask(
    client: httpx.Client, headers: Callable[[], Mapping[str, str]], timeout_s: float
) -> Ask:
    """Asks the harness at client as Zumi, each case on a new deep research thread
    with a fresh token from headers, marked as an eval run"""

    def ask(case: EvalCase, run_id: str) -> None:
        sent = dict(headers())
        thread = client.post(
            "/zumi/threads", headers=sent, json={"kind": "deep_research"}
        )
        thread.raise_for_status()
        client.post(
            "/zumi",
            headers=sent,
            timeout=timeout_s,
            json={
                "threadId": thread.json()["id"],
                "runId": run_id,
                "messages": [
                    {"id": "question", "role": "user", "content": case.question}
                ],
                "forwardedProps": {
                    "mode": "research" if case.mode == "quick" else "deep_research",
                    "source": "eval",
                },
            },
        ).raise_for_status()

    return ask


def _trace(run_id: str, wait_s: float) -> Trace:
    """The trace of run_id, waiting up to wait_s for it to reach MLflow; raises
    TrialUntraced"""
    deadline = time.monotonic() + wait_s
    while True:
        mlflow.flush_trace_async_logging()
        found = mlflow.search_traces(
            filter_string=f"trace.client_request_id = '{run_id}'",
            max_results=1,
            return_type="list",
        )
        if found:
            return found[0]
        if time.monotonic() > deadline:
            raise TrialUntraced(run_id)
        time.sleep(1)


def run_trial(
    case: EvalCase, ask: Ask, judges: Mapping[str, Judge], wait_s: float
) -> Trial:
    """Asks the case once and judges the answer: the answered judge first, then each
    checklist item when it answered, logging each verdict as feedback on the run's
    trace; a judge missing from judges gates nothing"""
    run_id = str(uuid4())
    ask(case, run_id)
    trace = _trace(run_id, wait_s)
    trace_id = trace.info.trace_id
    answer = str(
        next(span for span in trace.data.spans if span.parent_id is None).outputs or ""
    )
    inputs = {"question": case.question}
    leaked = tuple(
        url
        for span in trace.data.spans
        if span.name == "fetch_source"
        for url in [str((span.inputs or {}).get("url", ""))]
        if url.startswith(case.forbidden_sources)
    )
    answered = True
    if "answered" in judges:
        verdict = judges["answered"](inputs=inputs, outputs=answer)
        mlflow.log_assessment(trace_id=trace_id, assessment=verdict)
        answered = verdict.value is True
    failed: list[str] = []
    if answered and "checklist" in judges:
        for item, must_say in (
            *((item, True) for item in case.must_say),
            *((item, False) for item in case.must_not_say),
        ):
            verdict = judges["checklist"](
                inputs=inputs, outputs=answer, expectations={"item": item}
            )
            verdict.metadata = {"item": item, "must": "say" if must_say else "not_say"}
            mlflow.log_assessment(trace_id=trace_id, assessment=verdict)
            if (verdict.value is True) != must_say:
                failed.append(item)
    return Trial(
        run_id=run_id,
        trace_id=trace_id,
        answer=answer,
        answered=answered,
        failed_items=tuple(failed),
        leaked=leaked,
    )
