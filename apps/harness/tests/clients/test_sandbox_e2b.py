import os
import socket

import pytest
from e2b import AsyncSandbox, NotFoundException
from pydantic import SecretStr

from src.agents.sothoth.tools import open_browser, open_lean_proofs
from src.clients.sandbox import open_sandbox
from src.core.config import BrowserSandbox, E2BBrowser, SandboxSettings, SocksEgress

EGRESS_ADDRESS = os.environ.get("ZUMI_HARNESS_TEST_EGRESS_ADDRESS", "")
"""host:port of a SOCKS5 egress proxy behind TLS that E2B can reach"""

EGRESS_PASSWORD = os.environ.get("ZUMI_HARNESS_TEST_EGRESS_PASSWORD", "")
"""The egress proxy's password for its sandbox user"""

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


def _fetch(url: str) -> str:
    """A command that prints url's body, and fails when the sandbox can't reach it"""
    return (
        'python3 -c "import urllib.request; '
        f"print(urllib.request.urlopen('{url}', timeout=15).read().decode())\""
    )


@pytest.mark.skipif(
    not EGRESS_ADDRESS or not EGRESS_PASSWORD,
    reason="ZUMI_HARNESS_TEST_EGRESS_ADDRESS and _PASSWORD are not set, so there is no egress proxy to check",
)
async def test_a_real_sandbox_reaches_the_internet_only_through_the_egress_proxy():
    key = SecretStr(os.environ["E2B_API_KEY"])
    settings = SandboxSettings(
        timeout_s=120,
        egress=SocksEgress(
            kind="socks5", address=EGRESS_ADDRESS, password=SecretStr(EGRESS_PASSWORD)
        ),
    )
    proxy_ip = socket.gethostbyname(EGRESS_ADDRESS.rsplit(":", 1)[0])

    async with open_sandbox(settings, "base", key, "e2b-egress-test") as sandbox:
        backend = await sandbox.backend()
        seen_as = await backend.aexecute(_fetch("https://api.ipify.org"), timeout=30)
        bare_ip = await backend.aexecute(_fetch("https://1.1.1.1"), timeout=30)
        other_port = await backend.aexecute(
            _fetch("http://portquiz.net:8080"), timeout=30
        )
        udp = await backend.aexecute(
            'python3 -c "import socket; s = socket.socket(socket.AF_INET, '
            "socket.SOCK_DGRAM); s.settimeout(5); "
            "s.sendto(bytes.fromhex('abcd01000001000000000000076578616d706c6503636f6d0000010001'), "
            "('1.1.1.1', 53)); print(s.recvfrom(512))\"",
            timeout=30,
        )

    assert (seen_as.exit_code, seen_as.output.strip()) == (0, proxy_ip)
    assert bare_ip.exit_code != 0
    assert other_port.exit_code != 0
    assert udp.exit_code != 0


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


async def test_real_lean_sandboxes_fail_a_proof_with_sorry_and_pass_a_clean_one():
    key = SecretStr(os.environ["E2B_API_KEY"])

    async with open_lean_proofs(
        SandboxSettings(timeout_s=1800, command_timeout_s=900), key, "e2b-lean-test"
    ) as tool:
        failed, passed = [
            str(await tool.ainvoke({"source": f"import Mathlib\n\n{theorem}\n"}))
            for theorem in (
                "theorem two_add_two : 2 + 2 = 4 := sorry",
                "theorem two_add_two : 2 + 2 = 4 := by norm_num",
            )
        ]

    assert failed.startswith("Failed:\nLean reports a sorry.\n")
    assert passed.startswith("Passed:")
    assert "\ntwo_add_two : @Eq Nat " in passed
