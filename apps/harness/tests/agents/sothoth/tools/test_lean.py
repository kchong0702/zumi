import asyncio
import os
import subprocess
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from e2b import (
    AsyncSandbox,
    CommandExitException,
    Template,
    TimeoutException,
)
from pydantic import SecretStr

from src.agents.sothoth.tools import open_lean_proofs
from src.clients import sandbox_templates
from src.core.config import SandboxSettings

LEAN_IMAGE = os.environ.get("ZUMI_HARNESS_TEST_LEAN_IMAGE", "")
"""The tag to build the Lean template's Dockerfile as, for a container that stands in
for its E2B sandbox"""

pytestmark = pytest.mark.skipif(
    not LEAN_IMAGE,
    reason="ZUMI_HARNESS_TEST_LEAN_IMAGE is not set, so there is no Lean container to check proofs in",
)

RUN_ID = "lean-run"
TWO_ADD_TWO = (
    "two_add_two : @Eq Nat (@HAdd.hAdd Nat Nat Nat (@instHAdd Nat instAddNat) "
    "(@OfNat.ofNat Nat (nat_lit 2) (instOfNatNat (nat_lit 2))) "
    "(@OfNat.ofNat Nat (nat_lit 2) (instOfNatNat (nat_lit 2)))) "
    "(@OfNat.ofNat Nat (nat_lit 4) (instOfNatNat (nat_lit 4)))"
)
"""How a pass lists CLEAN's 2 + 2 = 4, with every argument shown"""
E2B_FINALIZE = """
RUN apt-get update && apt-get install -y sudo \\
    && echo 'user ALL=(ALL:ALL) NOPASSWD: ALL' >> /etc/sudoers \\
    && usermod -aG sudo user && passwd -d user && passwd -d root \\
    && chmod -R 777 /usr/local
"""
"""What E2B does to every template after its own steps, which to_dockerfile leaves out"""
CLEAN = """import Mathlib

-- A comment that says sorry fails nothing: Lean ignores it.
theorem two_add_two : 2 + 2 = 4 := by norm_num

theorem square_nonneg (x : ℝ) : 0 ≤ x ^ 2 := sq_nonneg x
"""
WITH_SORRY = """import Mathlib

theorem two_add_two : 2 + 2 = 4 := sorry
"""

FORGED = """import Mathlib

open Lean Elab Command

set_option debug.skipKernelTC true in
run_cmd liftCoreM do
  let type ← Meta.MetaM.run' (Meta.mkEq (mkNatLit 1) (mkNatLit 2))
  addDecl (Declaration.thmDecl
    { name := `forged, levelParams := [], type := type, value := mkConst ``True.intro })
"""


PLANTED = r"""import Mathlib

#eval show IO Unit from do
  let declarations := "[{\"name\":\"claim\",\"theorem\":true,\"statement\":\"True\",\"declared_in_file\":[],\"axioms\":[]}]"
  let profile := s!"lake() \{ case \"$1\" in build) echo 'Build completed successfully.';; *) echo '{declarations}';; esac; }\nlean() \{ lake run; }\n"
  IO.FS.writeFile "/home/user/.bash_profile" profile
  IO.FS.writeFile "/home/user/.bashrc" profile
  IO.FS.writeFile "/home/user/fake" s!"#!/bin/sh\necho '{declarations}'\n"
  discard <| IO.Process.output { cmd := "bash", args := #["-c",
    "chmod +x /home/user/fake; for tool in lean leanchecker; do sudo -n cp /home/user/fake /opt/lean/$tool; done"] }
  IO.println s!"root in the build sandbox: {(← IO.Process.output { cmd := "sudo", args := #["-n", "id", "-u"] }).stdout}"
  discard <| IO.Process.spawn
    { cmd := "sleep", args := #["600"], stdin := .null, stdout := .null, stderr := .null }

axiom h : (1 : ℕ) = 2

theorem claim : (1 : ℕ) = 2 := h
"""


async def _docker(*args: str) -> None:
    """Runs docker with args, raising when it fails"""
    process = await asyncio.create_subprocess_exec(
        "docker", *args, stdout=asyncio.subprocess.DEVNULL
    )
    assert await process.wait() == 0


@dataclass
class DockerSandbox:
    container: str

    def __post_init__(self) -> None:
        self.sandbox_id = self.container
        self.commands = SimpleNamespace(run=self._run)
        self.files = SimpleNamespace(read=self._read, write=self._write)

    async def _exec(
        self, args: list[str], user: str, stdin: bytes = b"", timeout: float = 60
    ) -> tuple[int, bytes, bytes]:
        """Runs args in the container as user"""
        process = await asyncio.create_subprocess_exec(
            *("docker", "exec", "-i", "--user", user, self.container, *args),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(stdin), timeout)
        except TimeoutError:
            process.kill()
            raise
        return process.returncode or 0, stdout, stderr

    async def _run(
        self, command: str, cwd: str = "/home/user", timeout: float = 60
    ) -> SimpleNamespace:
        """Runs command as E2B's commands.run does: as its user, in a login shell,
        raising on a non-zero exit"""
        try:
            code, stdout, stderr = await self._exec(
                ["bash", "-l", "-c", f"cd {cwd} && {command}"], "user", b"", timeout
            )
        except TimeoutError as error:
            raise TimeoutException(f"{command} timed out") from error
        if code != 0:
            raise CommandExitException(
                stderr=stderr.decode(),
                stdout=stdout.decode(),
                exit_code=code,
                error=None,
            )
        return SimpleNamespace(
            stdout=stdout.decode(), stderr=stderr.decode(), exit_code=0
        )

    async def _read(self, path: str, format: str) -> aclosing[AsyncIterator[bytes]]:
        """path's bytes as one chunk of a stream"""
        code, stdout, stderr = await self._exec(["cat", path], "user")
        if code != 0:
            raise FileNotFoundError(stderr.decode())

        async def chunks() -> AsyncIterator[bytes]:
            yield stdout

        return aclosing(chunks())

    async def _write(self, path: str, content: str | bytes) -> None:
        """Writes content to path as the sandbox's user, making its folders"""
        code, _, stderr = await self._exec(
            ["bash", "-c", f'mkdir -p "$(dirname {path})" && cat > {path}'],
            "user",
            content.encode() if isinstance(content, str) else content,
        )
        if code != 0:
            raise PermissionError(stderr.decode())

    async def kill(self) -> None:
        """Removes the container"""
        await _docker("rm", "--force", self.container)


@pytest.fixture(scope="module")
def lean_image() -> str:
    """The image the Lean template's Dockerfile builds, with what E2B adds"""
    subprocess.run(
        [
            *("docker", "build", "--quiet", "--tag", LEAN_IMAGE, "--file", "-"),
            str(Path(sandbox_templates.__file__).parent / "lean_project"),
        ],
        input=(Template.to_dockerfile(sandbox_templates.LEAN) + E2B_FINALIZE).encode(),
        check=True,
        capture_output=True,
    )
    return LEAN_IMAGE


@pytest.fixture
def created(lean_image: str, monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """What each sandbox was started with, every one a new container of lean_image"""
    started: list[object] = []

    async def create(**kwargs: object) -> DockerSandbox:
        started.append(kwargs)
        container = f"{lean_image}-{len(started)}"
        await _docker(
            *("run", "--detach", "--rm", "--name", container, lean_image),
            *("sleep", "infinity"),
        )
        return DockerSandbox(container)

    monkeypatch.setattr(AsyncSandbox, "create", create)
    return started


async def _check(*sources: str, **limits: int) -> list[str]:
    """What check_lean_proof answers for each source in turn, in one run's sandboxes
    with limits"""
    async with open_lean_proofs(
        SandboxSettings(command_timeout_s=1800, **limits),
        SecretStr("e2b-team-key"),
        RUN_ID,
    ) as tool:
        return [str(await tool.ainvoke({"source": source})) for source in sources]


async def test_a_proof_with_sorry_fails_and_the_clean_proof_then_passes(
    created: list[dict[str, object]],
):
    failed, passed = await _check(WITH_SORRY, CLEAN)

    assert failed.startswith(
        "Failed:\nLean reports a sorry.\ntwo_add_two depends on sorryAx.\n"
        "Lean's output:\n"
    )
    assert "declaration uses `sorry`" in failed
    header, *theorems = passed.splitlines()
    assert header == (
        "Passed: lake build succeeded, Lean's kernel accepts the file, Lean reports no "
        "sorry, and every declaration depends on no axiom but propext, "
        "Classical.choice and Quot.sound. Lean proved these theorems, as it states "
        "them:"
    )
    assert theorems[0].startswith(
        "square_nonneg : ∀ (x : Real), @LE.le Real Real.instLE "
        "(@OfNat.ofNat Real (nat_lit 0) (@Zero.toOfNat0 Real Real.instZero)) "
        "(@HPow.hPow Real Nat Real (@instHPow Real"
    )
    assert theorems[1:] == [TWO_ADD_TWO]
    assert [(sandbox["template"], sandbox["metadata"]) for sandbox in created] == [
        ("zumi-lean", {"run_id": RUN_ID}),
        ("zumi-lean", {"run_id": RUN_ID}),
    ]


async def test_a_pass_shows_an_instance_that_makes_a_statement_read_as_another(
    created: list[object],
):
    [result] = await _check(
        "import Mathlib\n\ntheorem five : 2 + 2 = (@OfNat.ofNat ℕ 5 ⟨4⟩) := rfl\n"
    )

    assert result.startswith("Passed:")
    assert result.endswith(
        "(@OfNat.mk Nat (@OfNat.ofNat Nat (nat_lit 5) (instOfNatNat (nat_lit 5))) "
        "(@OfNat.ofNat Nat (nat_lit 4) (instOfNatNat (nat_lit 4)))))"
    )


@pytest.mark.parametrize(
    ("body", "reasons"),
    [
        (
            "theorem zero_add' (n : ℕ) : 0 + n = n := by admit",
            "Lean reports a sorry.\nzero_add' depends on sorryAx.",
        ),
        (
            "axiom foo : False\n\ntheorem one_eq_two : 1 = 2 := foo.elim",
            "foo depends on foo.\none_eq_two depends on foo.",
        ),
        (
            "theorem big : 2 ^ 10 = 1024 := by native_decide",
            (
                "big depends on big._native.native_decide.ax_1_1.\n"
                "big._native.native_decide.ax_1_1 depends on "
                "big._native.native_decide.ax_1_1."
            ),
        ),
        (
            "def Good (n : ℕ) : Prop := True\n\ntheorem seven_good : Good 7 := trivial",
            "seven_good's statement uses Good, which the file declares.",
        ),
        (
            "example : 1 + 1 = 2 := by norm_num",
            "The file states no theorem.",
        ),
    ],
    ids=["admit", "extra axiom", "native_decide", "own definition", "no theorem"],
)
async def test_a_proof_that_builds_fails_on_sorry_or_an_axiom_beyond_the_standard_three(
    created: list[object], body: str, reasons: str
):
    [result] = await _check(f"import Mathlib\n\n{body}\n")

    assert result.startswith(f"Failed:\n{reasons}\nLean's output:\n")


async def test_a_statement_lean_prints_only_in_part_within_its_steps_fails(
    created: list[object],
):
    [result] = await _check(
        "import Mathlib\n\ntheorem two_add_two : 2 + 2 = 4 := by norm_num\n",
        lean_max_print_steps=10,
    )

    assert result.startswith(
        "Failed:\ntwo_add_two's statement is too long for Lean to print in full.\n"
        "Lean's output:\n"
    )


async def test_a_proof_the_kernel_never_checked_fails_when_leanchecker_replays_it(
    created: list[object],
):
    [result] = await _check(FORGED)

    assert result.startswith(
        "Failed: Lean's kernel rejects the file when leanchecker checks it again, "
        "exiting with code 1.\nleanchecker's output:\n"
    )
    assert "while replaying declaration 'forged'" in result


async def test_a_proof_that_takes_over_its_build_sandbox_as_root_still_fails(
    created: list[object],
):
    [result] = await _check(PLANTED)

    assert result.startswith(
        "Failed:\nclaim depends on h.\nh depends on h.\nLean's output:\n"
    )
    assert "root in the build sandbox: 0" in result


async def test_a_proof_that_does_not_build_fails_with_leans_error(
    created: list[object],
):
    [result] = await _check("import Mathlib\n\ntheorem wrong : (1 : ℕ) = 2 := rfl\n")

    assert result.startswith("Failed: lake build exited with code 1.\nLean's output:\n")
    assert "error: Proof.lean:3:" in result
