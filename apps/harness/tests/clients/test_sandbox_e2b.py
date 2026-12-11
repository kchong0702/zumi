import os

import pytest
from e2b import AsyncSandbox, NotFoundException
from pydantic import SecretStr

from src.agents.sothoth.tools import open_browser
from src.clients.sandbox import open_sandbox
from src.core.config import BrowserSandbox, E2BBrowser, SandboxSettings

pytestmark = pytest.mark.skipif(
    not os.environ.get("E2B_API_KEY"),
    reason="E2B_API_KEY is not set, so no real E2B sandbox can start",
)


async def test_a_real_sandbox_runs_a_command_without_internet_or_secrets_and_is_stopped():
    key = SecretStr(os.environ["E2B_API_KEY"])

    async with open_sandbox(
        SandboxSettings(timeout_s=120), "base", key, "e2b-test-run"
    ) as sandbox:
        backend = await sandbox.backend()
        sandbox_id = backend.id
        environment = await backend.aexecute("echo sandboxed && env")
        online = await backend.aexecute(
            "python3 -c \"import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)\"",
            timeout=30,
        )

    assert environment.output.startswith("sandboxed")
    assert key.get_secret_value() not in environment.output
    assert online.exit_code != 0
    with pytest.raises(NotFoundException):
        await AsyncSandbox.get_info(sandbox_id, api_key=key.get_secret_value())


async def test_a_real_browser_sandbox_is_driven_over_cdp_and_stopped(
    monkeypatch: pytest.MonkeyPatch,
):
    key = SecretStr(os.environ["E2B_API_KEY"])
    created: list[AsyncSandbox] = []
    start = AsyncSandbox.create

    async def create(**kwargs: object) -> AsyncSandbox:
        sandbox = await start(**kwargs)
        created.append(sandbox)
        return sandbox

    monkeypatch.setattr(AsyncSandbox, "create", create)
    async with open_browser(
        E2BBrowser(
            browser=BrowserSandbox(transport="e2b"),
            sandbox=SandboxSettings(timeout_s=120),
            api_key=key,
        ),
        "e2b-test-run",
    ) as tools:
        navigate = next(tool for tool in tools if tool.name == "browser_navigate")
        opened = str(
            await navigate.ainvoke({"url": "data:text/html,<title>Sandboxed</title>"})
        )

    assert "Page Title: Sandboxed" in opened
    with pytest.raises(NotFoundException):
        await AsyncSandbox.get_info(
            created[0].sandbox_id, api_key=key.get_secret_value()
        )
