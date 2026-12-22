import os
from collections.abc import Iterator

import pytest

from src.core.config import Settings, get_settings


def pytest_configure(config: pytest.Config) -> None:
    os.environ["ZUMI_HARNESS_OBSERVABILITY__TRACING_ENABLED"] = "false"
    os.environ["ZUMI_HARNESS_OBSERVABILITY__METRICS_ENABLED"] = "false"


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keeps the developer's .env and ZUMI_HARNESS_* variables out of tests"""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for key in list(os.environ):
        if key.startswith("ZUMI_HARNESS_"):
            monkeypatch.delenv(key)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
