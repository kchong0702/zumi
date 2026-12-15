from collections.abc import Collection
from pathlib import Path

from mlflow.entities.gateway_endpoint import (
    GatewayEndpointModelConfig,
    GatewayModelLinkageType,
)
from mlflow.genai.judges import make_judge
from mlflow.genai.judges.base import Judge
from mlflow.genai.scorers import ScorerSamplingConfig, get_scorer
from mlflow.tracking._tracking_service.utils import _get_store

from src.agents.prompt import read_prompt
from src.core.config import JudgeSettings, Settings
from src.evals.errors import JudgeNotConfigured, JudgeUnkeyed, JudgeUnreachable

PROMPTS = Path(__file__).with_name("prompts")
"""The folder that holds each judge's prompt, named after the judge"""


def judge_settings(settings: Settings, name: str) -> JudgeSettings:
    """The [[judges]] table of the eval judge named name, one of no agent; raises
    JudgeNotConfigured"""
    found = next(
        (
            judge
            for judge in settings.judges
            if judge.name == name and judge.agent is None
        ),
        None,
    )
    if found is None:
        raise JudgeNotConfigured(name)
    return found


def build_judge(settings: Settings, name: str, online: bool) -> Judge:
    """The MLflow judge of the [[judges]] table named name: on its MLflow AI Gateway
    endpoint when online, for the MLflow server, else on its model, glm through the
    gateway with the gateway's key"""
    judge = judge_settings(settings, name)
    instructions = read_prompt(PROMPTS / f"{name}.md")
    if online:
        return make_judge(
            name=name,
            instructions=instructions,
            model=f"gateway:/{judge.gateway_endpoint}",
            feedback_value_type=bool,
        )
    base_url = judge.base_url or (
        settings.gateway_url if judge.family == "glm" else None
    )
    if judge.family == "glm" and base_url is None:
        raise JudgeUnreachable(name)
    key = settings.gateway_key if base_url is not None else None
    return make_judge(
        name=name,
        instructions=instructions,
        model=f"{'anthropic' if judge.family == 'claude' else 'openai'}:/{judge.model}",
        feedback_value_type=bool,
        base_url=None
        if base_url is None
        else f"{str(base_url).rstrip('/')}/chat/completions",
        extra_headers=None
        if key is None
        else {"Authorization": f"Bearer {key.get_secret_value()}"},
    )


def _connect(settings: Settings, judge: JudgeSettings) -> None:
    """Creates the judge's MLflow AI Gateway endpoint, on its model through the
    gateway with the gateway's key, or puts the key and address in the one there"""
    base_url = judge.base_url or settings.gateway_url
    key = settings.gateway_key
    if base_url is None or key is None or judge.gateway_endpoint is None:
        raise JudgeUnkeyed(judge.name)
    name = judge.gateway_endpoint
    store = _get_store()
    secret = {"api_key": key.get_secret_value()}
    auth = {"api_base": str(base_url).rstrip("/")}
    found = next(
        (info for info in store.list_secret_infos() if info.secret_name == name), None
    )
    if found is None:
        found = store.create_gateway_secret(
            secret_name=name, secret_value=secret, provider="openai", auth_config=auth
        )
    else:
        store.update_gateway_secret(
            secret_id=found.secret_id, secret_value=secret, auth_config=auth
        )
    model = next(
        (
            model
            for model in store.list_gateway_model_definitions(secret_id=found.secret_id)
            if model.name == name
        ),
        None,
    ) or store.create_gateway_model_definition(
        name=name, secret_id=found.secret_id, provider="openai", model_name=judge.model
    )
    if not any(endpoint.name == name for endpoint in store.list_gateway_endpoints()):
        store.create_gateway_endpoint(
            name=name,
            model_configs=[
                GatewayEndpointModelConfig(
                    model_definition_id=model.model_definition_id,
                    linkage_type=GatewayModelLinkageType.PRIMARY,
                )
            ],
        )


def sync_judges(settings: Settings, calibrated: Collection[str]) -> list[str]:
    """Connects each calibrated eval judge with a sample_rate to its MLflow AI Gateway
    endpoint, registers it as a new version in the experiment and starts it on that
    share of real runs' traces; the names it started"""
    started: list[str] = []
    for judge in settings.judges:
        if (
            judge.agent is not None
            or judge.sample_rate is None
            or judge.name not in calibrated
        ):
            continue
        _connect(settings, judge)
        build_judge(settings, judge.name, online=True).register(name=judge.name).start(
            sampling_config=ScorerSamplingConfig(
                sample_rate=judge.sample_rate, filter_string="tags.source = 'real'"
            )
        )
        started.append(judge.name)
    return started


def stop_judges(settings: Settings) -> list[str]:
    """Stops each registered eval judge with a sample_rate grading traces; the names it
    stopped"""
    stopped: list[str] = []
    for judge in settings.judges:
        if judge.agent is None and judge.sample_rate is not None:
            get_scorer(name=judge.name).stop()
            stopped.append(judge.name)
    return stopped
