from decimal import Decimal

import pytest
from langchain_core.messages.ai import InputTokenDetails, UsageMetadata

from src.core.config import get_settings
from src.features.runs.pricing import model_cost


@pytest.mark.parametrize(
    ("model", "input_tokens", "details", "cost"),
    [
        ("claude-opus-5-5", 1_000_000, {}, "24"),
        ("claude-opus-5-5", 1_000_000, {"cache_read": 500_000}, "22.1"),
        (
            "claude-opus-5-5",
            1_000_000,
            {
                "cache_read": 500_000,
                "cache_creation": 0,
                "ephemeral_5m_input_tokens": 200_000,
                "ephemeral_1h_input_tokens": 100_000,
            },
            "22.7",
        ),
        ("gpt-6-luna", 272_000, {"cache_creation": 72_000}, "0.529"),
        (
            "gpt-6-luna",
            1_000_000,
            {"cache_read": 500_000, "cache_creation": 100_000},
            "0.865",
        ),
    ],
)
def test_a_call_costs_each_kind_of_token_at_its_price(
    model: str, input_tokens: int, details: InputTokenDetails, cost: str
):
    usage = UsageMetadata(
        input_tokens=input_tokens,
        output_tokens=1_000_000,
        total_tokens=input_tokens + 1_000_000,
        input_token_details=details,
    )

    assert model_cost(get_settings().spend, model, usage) == Decimal(cost)
