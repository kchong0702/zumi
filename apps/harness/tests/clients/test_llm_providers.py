import pytest
from langchain_core.messages import HumanMessage
from pydantic import HttpUrl, SecretStr

from src.clients.llm_providers import llm_provider
from src.core.config import ModelGatewaySettings, ModelSettings, Provider


@pytest.mark.parametrize(
    ("provider", "limit"),
    [
        ("anthropic", "max_tokens"),
        ("gateway", "max_completion_tokens"),
        ("openai", "max_output_tokens"),
    ],
)
@pytest.mark.parametrize(("override", "asked"), [(None, 1234), (99, 99)])
def test_a_model_is_asked_to_write_at_most_its_max_tokens_or_the_override(
    provider: Provider,
    limit: str,
    override: int | None,
    asked: int,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", "key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    model = llm_provider(
        "a-model",
        models={
            "a-model": ModelSettings(
                family="openai", provider=provider, max_tokens=1234
            )
        },
        reasoning_effort="low",
        max_tokens=override,
        gateway=ModelGatewaySettings(
            url=HttpUrl("http://gateway.invalid"), key=SecretStr("key")
        ),
    )

    assert model._get_request_payload([HumanMessage("Hi")])[limit] == asked
