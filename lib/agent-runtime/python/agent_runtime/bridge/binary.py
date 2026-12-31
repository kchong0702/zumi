import sys
import sysconfig
from pathlib import Path

from agent_runtime.errors import RuntimeStartError


def find_agent_runtime_bin() -> Path:
    """The agent-runtime binary that this package's wheel installed"""
    name = "agent-runtime" + (sysconfig.get_config_var("EXE") or "")
    site_packages = Path(__file__).resolve().parent.parent
    directories = dict.fromkeys(
        [
            Path(sysconfig.get_path("scripts")),
            Path(sysconfig.get_path("scripts", vars={"base": sys.base_prefix})),
            site_packages.parent.parent.parent / "bin",
            site_packages / "bin",
            Path(sysconfig.get_path("scripts", sysconfig.get_preferred_scheme("user"))),
        ]
    )
    for directory in directories:
        if (directory / name).is_file():
            return directory / name
    searched = "\n".join(f"- {directory}" for directory in directories)
    raise RuntimeStartError(f"{name} is not in any of these directories:\n{searched}")
