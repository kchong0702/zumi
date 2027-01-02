import asyncio
import time
from collections.abc import Callable, Mapping
from uuid import UUID

import httpx
import mlflow
from ag_ui.core import Event, RunFinishedEvent, RunFinishedInterruptOutcome
from mlflow.entities import Trace
from mlflow.genai.judges.base import Judge
from pydantic import BaseModel, ConfigDict, TypeAdapter
from uuid_utils.compat import uuid7

from src.clients.keycloak import client_token
from src.core.config import Settings
from src.evals.cases import EvalCase
from src.evals.errors import EvalsSignedOut, TrialUntraced

Ask = Callable[[EvalCase], UUID]
"""Runs a case's question on the harness; the id of the run whose answer is judged"""


class Trial(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run_id: UUID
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


def eval_token(settings: Settings) -> Callable[[], Mapping[str, str]]:
    """An Authorization header with a new access token of the Keycloak client
    EVALS_KEYCLOAK_CLIENT_ID on each call; raises EvalsSignedOut"""
    client_id = settings.evals_keycloak_client_id
    secret = settings.evals_keycloak_client_secret
    if client_id is None or secret is None:
        raise EvalsSignedOut
    auth = settings.auth.model_copy(
        update={
            "client_id": client_id,
            "token_url": settings.evals_keycloak_token_url or settings.auth.token_url,
        }
    )

    def headers() -> Mapping[str, str]:
        token = asyncio.run(client_token(auth, secret, settings.mcp.timeout_s))
        return {"Authorization": f"Bearer {token.access_token}"}

    return headers


def harness_ask(
    client: httpx.Client,
    headers: Callable[[], Mapping[str, str]],
    timeout_s: float,
    daily_limit: float,
) -> Ask:
    """Asks a case as an eval run at client, signed in by headers: quick in research
    mode on the general thread, deep on a new research thread, approving its plan"""

    def ask(case: EvalCase) -> UUID:
        props = {
            "mode": "research" if case.mode == "quick" else "deep_research",
            "source": "eval",
            "dailyLimit": daily_limit,
        }
        thread = client.post(
            "/threads",
            headers=headers(),
            json={"kind": "general" if case.mode == "quick" else "research"},
        )
        thread.raise_for_status()
        asked = uuid7()
        answered = client.post(
            "/runs",
            headers=headers(),
            timeout=timeout_s,
            json={
                "threadId": thread.json()["id"],
                "runId": str(asked),
                "messages": [
                    {"id": "question", "role": "user", "content": case.question}
                ],
                "forwardedProps": props,
            },
        )
        answered.raise_for_status()
        if case.mode == "quick":
            return asked
        ended = TypeAdapter(Event).validate_json(
            [
                line.removeprefix("data: ")
                for line in answered.text.splitlines()
                if line.startswith("data: ")
            ][-1]
        )
        if not isinstance(ended, RunFinishedEvent) or not isinstance(
            ended.outcome, RunFinishedInterruptOutcome
        ):
            return asked
        researched = uuid7()
        client.post(
            "/runs",
            headers=headers(),
            timeout=timeout_s,
            json={
                "threadId": thread.json()["id"],
                "runId": str(researched),
                "messages": [],
                "resume": [
                    {
                        "interruptId": ended.outcome.interrupts[0].id,
                        "status": "resolved",
                        "payload": {"type": "approve"},
                    }
                ],
                "forwardedProps": props,
            },
        ).raise_for_status()
        return researched

    return ask


def _trace(run_id: UUID, wait_s: float) -> Trace:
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
    run_id = ask(case)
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
