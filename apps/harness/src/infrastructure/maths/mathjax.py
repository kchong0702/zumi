import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from src.infrastructure.maths.errors import MathJaxFailed, MathJaxTimedOut

_SCRIPT = Path(__file__).parents[5] / "packages" / "mathjax-check" / "check.mjs"
"""The Node script that renders equations with MathJax"""


def mathjax_errors(
    equations: Sequence[tuple[str, bool]], timeout_s: float
) -> list[str | None]:
    """MathJax's error for each equation, LaTeX with whether it shows as a block, that
    MathJax can't render, else None, rendering them all in one Node process killed
    after timeout_s"""
    if not equations:
        return []
    try:
        ran = subprocess.run(
            ["node", str(_SCRIPT)],
            input=json.dumps(equations),
            capture_output=True,
            text=True,
            env={"PATH": os.environ.get("PATH", "")},
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise MathJaxTimedOut(timeout_s) from error
    if ran.returncode != 0:
        raise MathJaxFailed(f"Node failed to run the MathJax check: {ran.stderr}")
    return json.loads(ran.stdout)
