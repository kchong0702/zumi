import pytest
from pydantic import ValidationError

from src.core.config import (
    Settings,
)


def test_a_model_with_no_price_is_refused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ZUMI_HARNESS_MODELS", '{"openai": ["gpt-6-luna", "gpt-9"]}')

    with pytest.raises(ValidationError, match="openai gpt-9 has no price"):
        Settings()
