import asyncio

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


async def main() -> None:
    """Builds the code and browser templates on E2B under the names the settings
    give them"""
    settings = get_settings()
    if settings.e2b_api_key is None:
        raise SystemExit("E2B_API_KEY is not set")
    log = structlog.stdlib.get_logger()
    for template, name in (
        (CODE, settings.sandbox.template),
        (BROWSER, settings.sandbox.browser_template),
    ):
        await AsyncTemplate.build(
            template,
            name,
            api_key=settings.e2b_api_key.get_secret_value(),
            domain=settings.sandbox.domain,
            on_build_logs=lambda entry: log.info("template build", line=str(entry)),
        )


if __name__ == "__main__":
    asyncio.run(main())
