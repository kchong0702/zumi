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

DOCLING_MODELS = "/opt/docling-models"
"""Where the extraction template keeps Docling's models"""

EXTRACT = (
    Template()
    .from_python_image("3.13")
    .apt_install("chromium-headless-shell", no_install_recommends=True)
    .run_cmd(
        "pip install --no-cache-dir --extra-index-url"
        " https://download.pytorch.org/whl/cpu docling==2.158.0",
        user="root",
    )
    .run_cmd(
        f"docling-tools models download -o {DOCLING_MODELS} layout tableformer"
        " code_formula picture_classifier easyocr",
        user="root",
    )
    .set_envs({"DOCLING_ARTIFACTS_PATH": DOCLING_MODELS, "HF_HUB_OFFLINE": "1"})
)
"""Docling with its models, which reads PDFs, and headless Chromium, which renders
pages that need JavaScript"""

VISUALS = (
    Template()
    .from_image("manimcommunity/manim:v0.22.1")
    .run_cmd(
        "/opt/venv/bin/python -m pip install --no-cache-dir matplotlib==3.11.2",
        user="root",
    )
    .set_envs(
        {
            "PATH": "/opt/venv/bin:/usr/local/texlive/bin/linux:/usr/local/bin:/usr/bin:/bin"
        }
    )
)
"""Manim with its TeX Live and matplotlib, which draw maths animations and plots"""


DRAWIO_VERSION = "32.8.8"
"""The draw.io release whose web app the draw template draws with"""

DRAWIO = "/opt/drawio"
"""Where the draw template keeps draw.io's web app"""

PLAYWRIGHT_BROWSERS = "/opt/ms-playwright"
"""Where the draw template keeps Playwright's headless Chromium"""

DRAW = (
    Template()
    .from_python_image("3.13")
    .apt_install(["graphviz", "unzip"], no_install_recommends=True)
    .pip_install(["playwright==1.66.0"])
    .run_cmd(
        f"PLAYWRIGHT_BROWSERS_PATH={PLAYWRIGHT_BROWSERS}"
        " playwright install --with-deps --only-shell chromium",
        user="root",
    )
    .run_cmd(
        "curl -fsSL -o /tmp/draw.war https://github.com/jgraph/drawio/releases/download/"
        f"v{DRAWIO_VERSION}/draw.war && unzip -q /tmp/draw.war -d {DRAWIO}"
        " && rm /tmp/draw.war",
        user="root",
    )
)
"""draw.io's web app in headless Chromium, which draws and measures diagrams, and
Graphviz, which lays out the ones the drawer can't"""


async def main() -> None:
    """Builds the code, browser, extraction, draw and visuals templates on E2B under
    the names the settings give them"""
    settings = get_settings()
    if settings.e2b_api_key is None:
        raise SystemExit("E2B_API_KEY is not set")
    log = structlog.stdlib.get_logger()
    for template, name in (
        (CODE, settings.sandbox.template),
        (BROWSER, settings.sandbox.browser_template),
        (EXTRACT, settings.sandbox.extract_template),
        (DRAW, settings.sandbox.draw_template),
        (VISUALS, settings.sandbox.visuals_template),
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
