import pytest
from dependency_injector import providers
from langchain_core.messages import HumanMessage
from pydantic import HttpUrl, SecretStr

from src.app.container import Container
from src.core.config import ModelGatewaySettings, get_settings


def test_the_container_registers_every_agent_in_the_settings():
    container = Container()

    assert set(container.registry()) == {a.name for a in container.settings().agents}


def test_the_support_model_writes_at_most_its_own_max_tokens():
    settings = get_settings()
    container = Container()
    container.settings.override(
        providers.Object(
            settings.model_copy(
                update={
                    "model_gateway": ModelGatewaySettings(
                        url=HttpUrl("http://gateway.invalid"), key=SecretStr("key")
                    ),
                    "completion_gate": settings.completion_gate.model_copy(
                        update={
                            "support_model": "glm-5.3",
                            "support_max_tokens": 321,
                        }
                    ),
                }
            )
        )
    )

    payload = container.sothoth.support_model()._get_request_payload(
        [HumanMessage("Hi")]
    )

    assert payload["max_completion_tokens"] == 321


def test_an_agents_own_max_tokens_replaces_its_models(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "key")
    settings = get_settings()
    [sothoth, zumi] = settings.agents
    container = Container()
    container.settings.override(
        providers.Object(
            settings.model_copy(
                update={
                    "agents": (sothoth, zumi.model_copy(update={"max_tokens": 321}))
                }
            )
        )
    )

    asked = [
        agent.model()._get_request_payload([HumanMessage("Hi")])["max_output_tokens"]
        for agent in (container.zumi, container.sothoth)
    ]

    assert asked == [321, 32_000]


def test_only_the_retry_middleware_retries_an_agents_model(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", "key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    container = Container()
    container.settings.override(
        providers.Object(
            get_settings().model_copy(
                update={
                    "model_gateway": ModelGatewaySettings(
                        url=HttpUrl("http://gateway.invalid"), key=SecretStr("key")
                    ),
                }
            )
        )
    )

    assert container.zumi.model().max_retries == 0
    assert (
        container.named_model()("claude-opus-5-5", reasoning_effort="low").max_retries
        == 0
    )
    assert container.sothoth.support_model().max_retries == 2


def test_summarization_keeps_the_clients_retries(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "key")
    container = Container()

    assert container.zumi.model().max_retries == 0
    assert container.zumi.summarization_model().max_retries == 2
    assert container.sothoth.model().max_retries == 0
    assert container.sothoth.summarization_model().max_retries == 2
