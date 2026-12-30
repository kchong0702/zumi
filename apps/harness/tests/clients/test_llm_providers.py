import pytest
from langchain_core.messages import HumanMessage
from pydantic import HttpUrl, SecretStr

from src.clients.llm_providers import llm_provider
from src.core.config import Family, ModelGatewaySettings


@pytest.mark.parametrize(
    ("family", "limit"),
    [
        ("claude", "max_tokens"),
        ("glm", "max_completion_tokens"),
        ("openai", "max_output_tokens"),
    ],
)
def test_every_model_is_asked_to_write_at_most_max_tokens(
    family: Family, limit: str, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("OPENAI_API_KEY", "key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    model = llm_provider(
        family,
        "a-model",
        reasoning_effort="low",
        max_tokens=1234,
        gateway=ModelGatewaySettings(
            url=HttpUrl("http://gateway.invalid"), key=SecretStr("key")
        ),
    )

    assert model._get_request_payload([HumanMessage("Hi")])[limit] == 1234
