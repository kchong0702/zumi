import subprocess
import sys


def test_the_package_imports_without_langgraph_or_langchain() -> None:
    blocked = ["langgraph", "langchain", "langchain_core"]
    imported = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                f"import sys; sys.modules.update(dict.fromkeys({blocked!r})); "
                "import agent_runtime, agent_runtime.client, agent_runtime.worker, "
                "agent_runtime.bridge, agent_runtime.testing"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert imported.returncode == 0, imported.stderr
