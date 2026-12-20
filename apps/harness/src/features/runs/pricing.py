from decimal import Decimal

import structlog
from langchain_core.messages.ai import UsageMetadata

from src.core.config import SpendSettings


def model_usd(
    settings: SpendSettings, model: str | None, usage: UsageMetadata
) -> Decimal:
    """What one call to model cost in US dollars at its price in [spend.prices], the
    long request price when it read more than that starts at"""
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
        (usage["input_tokens"] - cached - written - written_1h)
        * price.input_usd_per_mtok
        + cached * price.cached_read_usd_per_mtok
        + written * price.cache_write_usd_per_mtok
        + written_1h * price.cache_write_1h_usd_per_mtok
        + usage["output_tokens"] * price.output_usd_per_mtok
    ) / 1_000_000
