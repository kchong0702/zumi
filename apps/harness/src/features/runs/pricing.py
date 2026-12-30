from decimal import Decimal

import structlog
from langchain_core.messages.ai import UsageMetadata

from src.core.config import SpendSettings


def model_cost(
    settings: SpendSettings, model: str | None, usage: UsageMetadata
) -> Decimal:
    """What one call to model cost at its price in [spend.prices], the long request
    price when it read more than that starts at"""
    price = settings.prices.get(model or "")
    if price is None:
        structlog.stdlib.get_logger().error("a model call has no price", model=model)
        return Decimal(0)

    details = usage.get("input_token_details", {})
    cached = details.get("cache_read", 0)
    written_1h = details.get("ephemeral_1h_input_tokens", 0)
    written = details.get("cache_creation", 0) + details.get(
        "ephemeral_5m_input_tokens", 0
    )

    long = price.long_request
    if long is not None and usage["input_tokens"] > long.over_input_tokens:
        price = long

    return (
        (usage["input_tokens"] - cached - written - written_1h) * price.input_per_mtok
        + cached * price.cached_read_per_mtok
        + written * price.cache_write_per_mtok
        + written_1h * price.cache_write_1h_per_mtok
        + usage["output_tokens"] * price.output_per_mtok
    ) / 1_000_000


def tool_cost(settings: SpendSettings, provider: str | None, results: int) -> Decimal:
    """What one tool call that provider answered with results cost, at its price in
    [spend.tool_prices] and [spend.result_prices]; nothing without a provider"""
    if provider is None:
        return Decimal(0)

    price = settings.tool_prices.get(provider)
    if price is None:
        structlog.stdlib.get_logger().error(
            "a tool provider has no price", provider=provider
        )
        return Decimal(0)

    more = settings.result_prices.get(provider)
    if more is None:
        return price
    return price + max(0, results - more.included) * more.per_result


def sandbox_cost(
    settings: SpendSettings, seconds: float, vcpus: int, memory_mb: int
) -> Decimal:
    """What an E2B sandbox that ran for seconds cost, at its price in [spend.sandbox]"""
    price = settings.sandbox
    if price is None:
        structlog.stdlib.get_logger().error("a sandbox has no price")
        return Decimal(0)

    return Decimal(seconds) * (
        vcpus * price.per_vcpu_s + Decimal(memory_mb) / 1024 * price.per_gib_s
    )
