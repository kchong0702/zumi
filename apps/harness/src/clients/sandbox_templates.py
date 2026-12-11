import asyncio
from pathlib import Path

import structlog
from e2b import AsyncTemplate, Template, wait_for_port

from src.core.config import get_settings

CDP_PORT = 9222
"""The port the browser sandbox's Chromium takes CDP on"""

DEVTOOLS_ACTIVE_PORT = "/tmp/chromium/DevToolsActivePort"
"""The file where the browser sandbox's Chromium writes its CDP port and path"""

CODE = (
    Template()
    .from_python_image("3.13")
    .pip_install(
        [
            "numpy==2.5.5",
            "scipy==1.18.1",
            "pandas==3.1.2",
            "matplotlib==3.11.2",
            "sympy==1.14.0",
            "scikit-learn==1.10.0",
        ]
    )
)
"""Python with the packages experiments use"""

BROWSER = (
    Template()
    .from_debian_image("trixie")
    .apt_install("chromium-headless-shell")
    .set_start_cmd(
        "chromium-headless-shell --no-sandbox --disable-gpu"
        " --user-data-dir=/tmp/chromium"
        f" --remote-debugging-port={CDP_PORT} about:blank",
        wait_for_port(CDP_PORT),
    )
)
"""Headless Chromium taking CDP on localhost, which E2B serves at the sandbox's URL"""

LEAN_FILES = Path(__file__).parent / "lean_project"
"""The Lean template's Lake project files, and Axioms.lean, which lists a checked
proof's declarations"""

LEAN_PROJECT = "/opt/proof"
"""The Lean sandbox's Lake project, whose Proof.lean holds the proof to check"""

LEAN_BIN = "/opt/lean"
"""The pinned Lean toolchain's binaries in the Lean sandbox"""

LEAN = (
    Template(file_context_path=LEAN_FILES)
    .from_ubuntu_image("24.04")
    .apt_install(["curl", "git", "ca-certificates"])
    .run_cmd(
        [
            "(id -u user || useradd --create-home user)",
            "git config --system --add safe.directory '*'",
            (
                "curl -sSfL https://github.com/leanprover/elan/releases/download"
                "/v4.5.0/elan-$(uname -m)-unknown-linux-gnu.tar.gz | tar -xz -C /tmp"
            ),
            (
                "ELAN_HOME=/opt/elan /tmp/elan-init -y --no-modify-path"
                " --default-toolchain none"
            ),
        ],
        user="root",
    )
    .copy(["lakefile.toml", "lean-toolchain"], f"{LEAN_PROJECT}/", user="root")
    .run_cmd(
        [
            f"cd {LEAN_PROJECT}",
            "export ELAN_HOME=/opt/elan",
            "echo 'import Mathlib' > Proof.lean",
            "/opt/elan/bin/lake exe cache get",
            "/opt/elan/bin/lake build Proof",
            f'ln -s "$(dirname "$(/opt/elan/bin/elan which lean)")" {LEAN_BIN}',
            "chmod -R a+rX .lake/packages",
            "chown -R user Proof.lean .lake/build",
        ],
        user="root",
    )
)
"""Lean 4 and Mathlib, pinned and built, in a Lake project whose Proof.lean the
sandbox's user writes"""


async def main() -> None:
    """Builds the code, browser and Lean templates on E2B under the names the settings
    give them, the Lean one with the memory they give it"""
    settings = get_settings()
    if settings.e2b_api_key is None:
        raise SystemExit("E2B_API_KEY is not set")
    log = structlog.stdlib.get_logger()
    for template, name, memory_mb in (
        (CODE, settings.sandbox.template, None),
        (BROWSER, settings.sandbox.browser_template, None),
        (LEAN, settings.sandbox.lean_template, settings.sandbox.lean_memory_mb),
    ):
        await AsyncTemplate.build(
            template,
            name,
            memory_mb=memory_mb,
            api_key=settings.e2b_api_key.get_secret_value(),
            domain=settings.sandbox.domain,
            on_build_logs=lambda entry: log.info("template build", line=str(entry)),
        )


if __name__ == "__main__":
    asyncio.run(main())
