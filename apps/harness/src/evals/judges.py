import os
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
from pydantic import HttpUrl, SecretStr

from src.agents.prompt import read_prompt
from src.core.config import Settings
from src.evals.errors import EvalsModelUnset, JudgeNotConfigured

PROMPTS = Path(__file__).with_name("prompts")
"""The folder that holds each judge's prompt, named after the judge"""


def evals_model(settings: Settings) -> tuple[HttpUrl, SecretStr, str]:
    """EVALS_MODEL_BASE_URL, EVALS_MODEL_API_KEY and EVALS_MODEL_NAME; raises
    EvalsModelUnset when one is unset"""
    base_url = settings.evals_model_base_url
    key = settings.evals_model_api_key
    name = settings.evals_model_name
    if base_url is None or key is None or name is None:
        raise EvalsModelUnset()
    return base_url, key, name


def build_judge(settings: Settings, name: str, online: bool) -> Judge:
    """The eval judge named name: on its MLflow AI Gateway endpoint when online, for
    the MLflow server, else on the evals model; raises JudgeNotConfigured"""
    if not any(judge.name == name and judge.agent is None for judge in settings.judges):
        raise JudgeNotConfigured(name)
    instructions = read_prompt(PROMPTS / f"{name}.md")
    if online:
        return make_judge(
            name=name,
            instructions=instructions,
            model=f"gateway:/{name}",
            feedback_value_type=bool,
        )
    base_url, key, model = evals_model(settings)
    os.environ["OPENAI_API_KEY"] = key.get_secret_value()
    return make_judge(
        name=name,
        instructions=instructions,
        model=f"openai:/{model}",
        feedback_value_type=bool,
        base_url=f"{str(base_url).rstrip('/')}/chat/completions",
    )


def _connect(settings: Settings, name: str) -> None:
    """Creates the judge's MLflow AI Gateway endpoint, named after it, on the evals
    model, or puts the evals model in the one there"""
    base_url, key, model_name = evals_model(settings)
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
    )
    if model is None:
        model = store.create_gateway_model_definition(
            name=name,
            secret_id=found.secret_id,
            provider="openai",
            model_name=model_name,
        )
    else:
        store.update_gateway_model_definition(
            model_definition_id=model.model_definition_id, model_name=model_name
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
        _connect(settings, judge.name)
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
