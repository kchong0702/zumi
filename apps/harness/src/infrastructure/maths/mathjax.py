import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from src.infrastructure.maths.errors import MathJaxFailed

_SCRIPT = Path(__file__).parents[3] / "mathjax" / "check.mjs"
"""The Node script that renders equations with MathJax"""


def mathjax_errors(equations: Sequence[tuple[str, bool]]) -> list[str | None]:
    """MathJax's error for each equation, LaTeX with whether it shows as a block, that
    MathJax can't render, else None, rendering them all in one Node process"""
    if not equations:
        return []
    ran = subprocess.run(
        ["node", str(_SCRIPT)],
        input=json.dumps(equations),
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", "")},
        check=False,
    )
    if ran.returncode != 0:
        raise MathJaxFailed(f"Node failed to run the MathJax check: {ran.stderr}")
    return json.loads(ran.stdout)
