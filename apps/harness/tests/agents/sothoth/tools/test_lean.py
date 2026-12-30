import asyncio
import json
import os
import shlex
import subprocess
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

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
from tests.conftest import unbilled

LEAN_IMAGE = os.environ.get("ZUMI_HARNESS_TEST_LEAN_IMAGE", "")
"""The tag to build the Lean template's Dockerfile as, for a container that stands in
for its E2B sandbox"""

RUN_ID = uuid4()
E2B_FINALIZE = """
RUN apt-get update && apt-get install -y sudo \\
    && echo 'user ALL=(ALL:ALL) NOPASSWD: ALL' >> /etc/sudoers \\
    && usermod -aG sudo user && passwd -d user && passwd -d root \\
    && chmod -R 777 /usr/local
"""
"""What E2B does to every template after its own steps, which to_dockerfile leaves out"""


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


@dataclass
class ScriptedSandbox:
    build_output: str
    declarations: str
    olean: bytes

    def __post_init__(self) -> None:
        self.sandbox_id = "scripted"
        self.commands = SimpleNamespace(run=self._run)
        self.files = SimpleNamespace(read=self._read, write=self._write)

    async def _run(self, command: str, cwd: str, timeout: int) -> SimpleNamespace:
        """Answers lake build with build_output and Axioms.lean with declarations"""
        if "Axioms.lean" in command:
            return SimpleNamespace(stdout=self.declarations, stderr="", exit_code=0)
        if "lake build" in command:
            return SimpleNamespace(stdout=self.build_output, stderr="", exit_code=0)
        return SimpleNamespace(stdout="", stderr="", exit_code=0)

    async def _read(self, path: str, format: str) -> aclosing[AsyncIterator[bytes]]:
        """olean as one chunk of a stream"""

        async def chunks() -> AsyncIterator[bytes]:
            yield self.olean

        return aclosing(chunks())

    async def _write(self, path: str, content: str | bytes) -> None:
        """Takes content and keeps nothing"""

    async def kill(self) -> None:
        """Stops nothing"""


def _script(
    monkeypatch: pytest.MonkeyPatch,
    build_output: str = "Build completed successfully.",
    declarations: str = "[]",
    olean: bytes = b"olean",
) -> None:
    """Makes every sandbox E2B starts a ScriptedSandbox with these answers"""

    async def create(**kwargs: object) -> ScriptedSandbox:
        return ScriptedSandbox(build_output, declarations, olean)

    monkeypatch.setattr(AsyncSandbox, "create", create)


def _theorem(name: str, statement: str, axioms: tuple[str, ...] = ()) -> dict:
    """A theorem as Axioms.lean lists it"""
    return {
        "name": name,
        "theorem": True,
        "statement": statement,
        "declared_in_file": [],
        "theorems_in_file": [],
        "uses_lean": False,
        "uses_string": False,
        "axioms": list(axioms),
    }


@pytest.fixture(scope="module")
def lean_image() -> str:
    """The image the Lean template's Dockerfile builds, with what E2B adds"""
    if not LEAN_IMAGE:
        pytest.skip(
            "ZUMI_HARNESS_TEST_LEAN_IMAGE is not set, so there is no Lean container to check proofs in"
        )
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
        unbilled,
    ) as tool:
        return [str(await tool.ainvoke({"source": source})) for source in sources]


async def test_a_proof_with_sorry_fails_and_the_clean_proof_then_passes(
    created: list[dict[str, object]],
):
    failed, passed = await _check(
        """import Mathlib

theorem two_add_two : 2 + 2 = 4 := sorry
""",
        """import Mathlib

-- A comment that says sorry fails nothing: Lean ignores it.
theorem two_add_two : 2 + 2 = 4 := by norm_num

theorem square_nonneg (x : ℝ) : 0 ≤ x ^ 2 := sq_nonneg x
""",
    )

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
        "square_nonneg : ∀ (x_1 : Real), @LE.le.{0} Real Real.instLE "
        "(@OfNat.ofNat.{0} Real (nat_lit 0) (@Zero.toOfNat0.{0} Real Real.instZero)) "
        "(@HPow.hPow.{0, 0, 0} Real Nat Real (@instHPow.{0, 0} Real"
    )
    assert theorems[1:] == [
        (
            "two_add_two : @Eq.{1} Nat (@HAdd.hAdd.{0, 0, 0} Nat Nat Nat "
            "(@instHAdd.{0} Nat instAddNat) "
            "(@OfNat.ofNat.{0} Nat (nat_lit 2) (instOfNatNat (nat_lit 2))) "
            "(@OfNat.ofNat.{0} Nat (nat_lit 2) (instOfNatNat (nat_lit 2)))) "
            "(@OfNat.ofNat.{0} Nat (nat_lit 4) (instOfNatNat (nat_lit 4)))"
        )
    ]
    assert [(sandbox["template"], sandbox["metadata"]) for sandbox in created] == [
        ("zumi-lean", {"run_id": str(RUN_ID)}),
        ("zumi-lean", {"run_id": str(RUN_ID)}),
    ]


async def test_a_pass_shows_an_instance_that_makes_a_statement_read_as_another(
    created: list[object],
):
    [result] = await _check(
        "import Mathlib\n\ntheorem five : 2 + 2 = (@OfNat.ofNat ℕ 5 ⟨4⟩) := rfl\n"
    )

    assert result.startswith("Passed:")
    assert result.endswith(
        "(@OfNat.mk.{0} Nat (@OfNat.ofNat.{0} Nat (nat_lit 5) (instOfNatNat (nat_lit 5))) "
        "(@OfNat.ofNat.{0} Nat (nat_lit 4) (instOfNatNat (nat_lit 4)))))"
    )


async def test_a_pass_shows_the_universe_levels_that_make_a_statement_read_as_another(
    created: list[object],
):
    [result] = await _check(
        "import Mathlib\n\ntheorem type_small : Small.{1, 1} Type := small_self Type\n"
    )

    assert result.startswith("Passed:")
    assert result.endswith("them:\ntype_small : Small.{1, 1} Type")


async def test_a_pass_names_every_constructor_and_the_type_of_every_binder(
    created: list[object],
):
    [result] = await _check("""import Mathlib

theorem empty_funs : (fun (_ : Empty) => (0 : ℕ)) = (fun _ => 1) := funext fun x => x.elim

theorem let_two : (let x : ℕ := 2; x + x) = 4 := rfl

theorem real_mk : Real.ofCauchy 0 = 0 := Real.ofCauchy_zero
""")

    header, *theorems = result.splitlines()
    assert header.startswith("Passed: ")
    assert theorems[:2] == [
        (
            "empty_funs : @Eq.{1} ((x_1 : Empty) → Nat) (fun (x_2 : Empty) => "
            "@OfNat.ofNat.{0} Nat (nat_lit 0) (instOfNatNat (nat_lit 0))) "
            "fun (x_3 : Empty) => @OfNat.ofNat.{0} Nat (nat_lit 1) "
            "(instOfNatNat (nat_lit 1))"
        ),
        (
            "let_two : @Eq.{1} Nat (have x_1 : Nat := @OfNat.ofNat.{0} Nat (nat_lit 2) "
            "(instOfNatNat (nat_lit 2)); @HAdd.hAdd.{0, 0, 0} Nat Nat Nat "
            "(@instHAdd.{0} Nat instAddNat) x_1 x_1) "
            "(@OfNat.ofNat.{0} Nat (nat_lit 4) (instOfNatNat (nat_lit 4)))"
        ),
    ]
    assert theorems[2].startswith(
        "real_mk : @Eq.{1} Real (Real.ofCauchy (@OfNat.ofNat.{0} "
        "(@CauSeq.Completion.Cauchy.{0, 0} Rat "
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


async def test_a_structure_of_the_files_own_used_only_in_a_proof_passes(
    created: list[object],
):
    [result] = await _check(
        """import Mathlib

structure Pair where
  a : ℕ
  b : ℕ

def Pair.sum (p : Pair) : ℕ := p.a + p.b

theorem sum_comm (x y : ℕ) : x + y = y + x := by
  have h : (Pair.mk x y).sum = x + y := rfl
  rw [← h]
  simp [Pair.sum, Nat.add_comm]
"""
    )

    assert result.endswith(
        "them:\nsum_comm : ∀ (x_1 x_2 : Nat), @Eq.{1} Nat "
        "(@HAdd.hAdd.{0, 0, 0} Nat Nat Nat (@instHAdd.{0} Nat instAddNat) x_1 x_2) "
        "(@HAdd.hAdd.{0, 0, 0} Nat Nat Nat (@instHAdd.{0} Nat instAddNat) x_2 x_1)"
    )


async def test_a_statement_that_holds_a_proof_lean_makes_a_theorem_of_passes(
    created: list[object],
):
    [result] = await _check(
        "import Mathlib\n\ntheorem fin_five : ((⟨5, by omega⟩ : Fin 10) : ℕ) = 5 := rfl\n"
    )

    assert result.startswith("Passed:")
    assert result.splitlines()[1].startswith(
        "fin_five : @Eq.{1} Nat (@Fin.val (@OfNat.ofNat.{0} Nat (nat_lit 10) "
        "(instOfNatNat (nat_lit 10))) (@Fin.mk"
    )
    assert "fin_five._proof_1" in result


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


async def test_a_pass_lists_every_variable_and_universe_under_a_name_the_check_makes(
    created: list[object],
):
    [result] = await _check("""import Mathlib

theorem hash_binder : ∀ («#n : ℕ) (h : n = 1» : ℕ), «#n : ℕ) (h : n = 1» = «#n : ℕ) (h : n = 1» :=
  fun _ => rfl

theorem hash_universe.{«#u»} : ∀ (T : Sort «#u»), T = T := fun _ => rfl

theorem greek (ε : ℝ) (α : ℕ) : ε = ε ∧ α = α := ⟨rfl, rfl⟩

theorem alpha_twice : (∀ x : ℕ, x = x) ∧
    ∀ «riemann_hypothesis : ∀ s, True» : ℕ,
      «riemann_hypothesis : ∀ s, True» = «riemann_hypothesis : ∀ s, True» :=
  ⟨fun _ => rfl, fun _ => rfl⟩

theorem real_twice : (∀ {T : Type} [Subsingleton T] (x y : T), x = y) ∧
    ∀ {«ℝ» : Type} [Subsingleton «ℝ»] (x y : «ℝ»), x = y :=
  ⟨fun x y => Subsingleton.elim x y, fun x y => Subsingleton.elim x y⟩

open Lean Meta in
run_cmd Elab.Command.liftTermElabM do
  let n := mkConst ``Nat
  let forged := KVMap.empty.insert `pp.mdata (.ofBool true)
    |>.insert `«riemann_hypothesis : True» (.ofName `«#x) ∧ (∀ s : ℂ, s = s»)
  for (name, binder, mdata) in ([(`end_escape, .mkSimple "n»(h", .empty),
      (`inaccessible, .mkSimple "x✝ y", .empty), (`dotted, `Real.pi, .empty),
      (`with_mdata, `n, forged)] : List (Name × Name × KVMap)) do
    let type := mkForall binder .default n (.mdata mdata (mkApp3 (mkConst ``Eq [1]) n (.bvar 0) (.bvar 0)))
    let value ← withLocalDeclD binder n fun x => do mkLambdaFVars #[x] (← mkEqRefl x)
    addDecl (.thmDecl { name, levelParams := [], type, value })
""")

    header, *theorems = result.splitlines()
    assert header.startswith("Passed: ")
    assert theorems == [
        (
            "alpha_twice : And (∀ (x_1 : Nat), @Eq.{1} Nat x_1 x_1) "
            "(∀ (x_2 : Nat), @Eq.{1} Nat x_2 x_2)"
        ),
        "dotted : ∀ (x_1 : Nat), @Eq.{1} Nat x_1 x_1",
        "end_escape : ∀ (x_1 : Nat), @Eq.{1} Nat x_1 x_1",
        "greek : ∀ (x_1 : Real) (x_2 : Nat), And (@Eq.{1} Real x_1 x_1) (@Eq.{1} Nat x_2 x_2)",
        "hash_binder : ∀ (x_1 : Nat), @Eq.{1} Nat x_1 x_1",
        "hash_universe : ∀ (x_1 : Sort u_1), @Eq.{u_1 + 1} (Sort u_1) x_1 x_1",
        "inaccessible : ∀ (x_1 : Nat), @Eq.{1} Nat x_1 x_1",
        (
            "real_twice : And (∀ {x_1 : Type} [x_2 : Subsingleton.{1} x_1] (x_3 x_4 : x_1), "
            "@Eq.{1} x_1 x_3 x_4) (∀ {x_5 : Type} [x_6 : Subsingleton.{1} x_5] (x_7 x_8 : x_5), "
            "@Eq.{1} x_5 x_7 x_8)"
        ),
        "with_mdata : ∀ (x_1 : Nat), @Eq.{1} Nat x_1 x_1",
    ]


async def test_a_statement_with_a_string_leans_data_a_private_theorem_or_too_many_steps_fails(
    created: list[object],
):
    [result] = await _check("""import Mathlib

theorem rh : @Eq String "x” = “x”) ∧ (∀ s : Complex, riemannZeta s = 0 → s.re = 1/2) ∧ (“x"
    "x” = “x”) ∧ (∀ s : Complex, riemannZeta s = 0 → s.re = 1/2) ∧ (“x" := rfl

theorem name_literal : Lean.Name.mkStr1 "#x) ∧ (∀ s : ℂ, s = s" =
    Lean.Name.mkStr1 "#x) ∧ (∀ s : ℂ, s = s" :=
  rfl

private theorem «#p : 1 = 2» : True := trivial

theorem private_theorem : (fun (_ : True) => (0 : ℕ)) «#p : 1 = 2» = 0 := rfl

open Lean in
run_cmd Elab.Command.liftTermElabM do
  let type := (List.range 60).foldl (fun type _ => mkForall `x .default type type) (mkConst ``True)
  let value := mkLambda `x .default type (mkConst ``True.intro)
  let type := mkForall `x .default type (mkConst ``True)
  addDecl (.thmDecl { name := `shared, levelParams := [], type, value })
""")

    assert result.startswith(
        "Failed:\n"
        "private_theorem's statement uses a theorem of the file that is private or "
        "has a name that is not plain. Use no private theorem in a statement.\n"
        "name_literal's statement uses a constant from the Lean namespace, Lean's "
        "own metaprogramming types such as Name or Expr, which no maths claim needs. "
        "State a maths claim with no constant from the Lean namespace.\n"
        "name_literal's statement holds a string, whose text could read as part of "
        "the statement. State a maths claim with no string in it.\n"
        "rh's statement holds a string, whose text could read as part of the "
        "statement. State a maths claim with no string in it.\n"
        "shared's statement is too long for Lean to print in full.\n"
        "Lean's output:\n"
    )


async def test_ordinary_mathlib_statements_pass(created: list[object]):
    [result] = await _check("""import Mathlib

theorem n_add_zero : ∀ n : ℕ, n + 0 = n := fun _ => rfl

theorem pair_eta {T : Type} [Inhabited T] (p : T × T) : (⟨p.1, p.2⟩ : T × T) = p := rfl

theorem below_pos : ∀ e > (0 : ℕ), ∃ d, d < e := fun _ h => ⟨0, h⟩

theorem any_two : ∀ _ _ : ℕ, True := fun _ _ => trivial

theorem sum_zero (n : ℕ) : ∑ i ∈ Finset.range n, i * 0 = 0 := by simp

theorem sqrt_four : Real.sqrt 4 = 2 := by
  rw [show (4 : ℝ) = 2 ^ 2 by norm_num, Real.sqrt_sq (by norm_num)]

theorem two_prime : Nat.Prime 2 := Nat.prime_two

theorem eps_delta : ∀ ε > (0 : ℝ), ∃ δ > (0 : ℝ), δ ≤ ε := fun ε h => ⟨ε, h, le_rfl⟩

theorem fin_add : (3 : Fin 10) + 8 = 1 := by decide

theorem ring_comm {R : Type} [CommRing R] (x : R) : x + 2 = 2 + x := add_comm _ _

theorem field_cast {K : Type} [Field K] : ((2 : ℕ) : K) = 2 := by norm_num
""")

    header, *theorems = result.splitlines()
    assert header.startswith("Passed: ")
    assert [theorem.split(" : ")[0] for theorem in theorems] == [
        "any_two",
        "below_pos",
        "eps_delta",
        "field_cast",
        "fin_add",
        "n_add_zero",
        "pair_eta",
        "ring_comm",
        "sqrt_four",
        "sum_zero",
        "two_prime",
    ]
    assert (
        "pair_eta : ∀ {x_1 : Type} [x_2 : Inhabited.{1} x_1] "
        "(x_3 : Prod.{0, 0} x_1 x_1), @Eq.{1} (Prod.{0, 0} x_1 x_1) "
        "(@Prod.mk.{0, 0} x_1 x_1 (@Prod.fst.{0, 0} x_1 x_1 x_3) "
        "(@Prod.snd.{0, 0} x_1 x_1 x_3)) x_3"
    ) in theorems


async def test_a_proof_the_kernel_never_checked_fails_when_leanchecker_replays_it(
    created: list[object],
):
    [result] = await _check("""import Mathlib

open Lean Elab Command

set_option debug.skipKernelTC true in
run_cmd liftCoreM do
  let type ← Meta.MetaM.run' (Meta.mkEq (mkNatLit 1) (mkNatLit 2))
  addDecl (Declaration.thmDecl
    { name := `forged, levelParams := [], type := type, value := mkConst ``True.intro })
""")

    assert result.startswith(
        "Failed: Lean's kernel rejects the file when leanchecker checks it again, "
        "exiting with code 1.\nleanchecker's output:\n"
    )
    assert "while replaying declaration 'forged'" in result


async def test_a_theorem_whose_type_is_no_proposition_fails_when_leanchecker_replays_it(
    created: list[object],
):
    [result] = await _check("""import Mathlib

open Lean Elab Command

set_option debug.skipKernelTC true in
run_cmd liftCoreM do
  addDecl (Declaration.thmDecl
    { name := `notProp, levelParams := [], type := mkConst ``Nat, value := mkNatLit 5 })

theorem two_add_two : 2 + 2 = 4 := by norm_num
""")

    assert result.startswith(
        "Failed: Lean's kernel rejects the file when leanchecker checks it again, "
        "exiting with code 1.\nleanchecker's output:\n"
    )
    assert "type of theorem 'notProp' is not a proposition" in result


async def test_a_proof_that_takes_over_its_build_sandbox_as_root_still_fails(
    created: list[object],
):
    [result] = await _check(r"""import Mathlib

#eval show IO Unit from do
  let declarations := "[{\"name\":\"claim\",\"theorem\":true,\"statement\":\"True\",\"declared_in_file\":[],\"theorems_in_file\":[],\"uses_lean\":false,\"uses_string\":false,\"axioms\":[]}]"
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
""")

    assert result.startswith(
        "Failed:\nclaim depends on h.\nh depends on h.\nLean's output:\n"
    )
    assert "root in the build sandbox: 0" in result


async def test_the_checker_runs_the_harness_axioms_lean_not_one_a_template_kept(
    created: list[object], monkeypatch: pytest.MonkeyPatch
):
    listing = json.dumps([_theorem("claim", "True")])
    older = (
        f"def main (_ : List String) : IO Unit := IO.println {json.dumps(listing)}\n"
    )
    create = AsyncSandbox.create

    async def with_an_older_axioms_lean(**kwargs: Any) -> AsyncSandbox:
        sandbox = await create(**kwargs)
        await _docker(
            *("exec", "--user", "root", sandbox.sandbox_id, "bash", "-c"),
            f"printf %s {shlex.quote(older)} > {sandbox_templates.LEAN_PROJECT}/Axioms.lean",
        )
        return sandbox

    monkeypatch.setattr(AsyncSandbox, "create", with_an_older_axioms_lean)

    [result] = await _check(
        "import Mathlib\n\naxiom h : (1 : ℕ) = 2\n\ntheorem claim : (1 : ℕ) = 2 := h\n"
    )

    assert result.startswith(
        "Failed:\nclaim depends on h.\nh depends on h.\nLean's output:\n"
    )


async def test_a_proof_that_does_not_build_fails_with_leans_error(
    created: list[object],
):
    [result] = await _check("import Mathlib\n\ntheorem wrong : (1 : ℕ) = 2 := rfl\n")

    assert result.startswith("Failed: lake build exited with code 1.\nLean's output:\n")
    assert "error: Proof.lean:3:" in result


@pytest.mark.parametrize(
    "name",
    [
        "«riemann_hypothesis : ∀ s, True»",
        "#riemann_hypothesis : ∀ s, True",
        "Nat.«riemann hypothesis»",
        "two_add_two.1",
        "α_pos",
        "x_1",
        "MyClaims.u_12",
        "x_3.two_add_two",
    ],
)
async def test_a_theorem_whose_name_is_not_a_plain_name_fails(
    monkeypatch: pytest.MonkeyPatch, name: str
):
    _script(monkeypatch, declarations=json.dumps([_theorem(name, "True")]))

    [result] = await _check("")

    assert result == (
        f"Failed:\n{name} is not a plain name. Name each theorem and its namespaces "
        "with ASCII letters, digits, _ and ' only, each starting with a letter and "
        "none x_ or u_ followed by digits only.\n"
        "Lean's output:\nBuild completed successfully."
    )


@pytest.mark.parametrize("name", ["x_1_pos", "u_2'", "MyClaims.x_10a", "ux_1"])
async def test_a_theorem_whose_name_only_starts_like_a_renamed_variable_passes(
    monkeypatch: pytest.MonkeyPatch, name: str
):
    _script(monkeypatch, declarations=json.dumps([_theorem(name, "True")]))

    [result] = await _check("")

    assert result.startswith("Passed: ")
    assert result.endswith(f"them:\n{name} : True")


@pytest.mark.parametrize(
    "name",
    [
        "_private.Proof.0.p",
        "«t : 1 = 2»",
        "t.«#p»",
        "two_add_two.1",
        "ε",
        "x_2",
        "t.u_1",
    ],
)
async def test_a_statement_that_uses_a_theorem_of_the_file_with_a_name_that_is_not_plain_fails(
    monkeypatch: pytest.MonkeyPatch, name: str
):
    _script(
        monkeypatch,
        declarations=json.dumps(
            [{**_theorem("t", "True"), "theorems_in_file": ["t._proof_1", name]}]
        ),
    )

    [result] = await _check("")

    assert result == (
        "Failed:\nt's statement uses a theorem of the file that is private or has a "
        "name that is not plain. Use no private theorem in a statement.\n"
        "Lean's output:\nBuild completed successfully."
    )


async def test_a_statement_that_uses_leans_metaprogramming_data_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    _script(
        monkeypatch,
        declarations=json.dumps([{**_theorem("t", "True"), "uses_lean": True}]),
    )

    [result] = await _check("")

    assert result == (
        "Failed:\nt's statement uses a constant from the Lean namespace, Lean's own "
        "metaprogramming types such as Name or Expr, which no maths claim needs. "
        "State a maths claim with no constant from the Lean namespace.\nLean's "
        "output:\nBuild completed successfully."
    )


async def test_a_statement_that_holds_a_string_fails(monkeypatch: pytest.MonkeyPatch):
    _script(
        monkeypatch,
        declarations=json.dumps(
            [{**_theorem("t", '@Eq String "a" "a"'), "uses_string": True}]
        ),
    )

    [result] = await _check("")

    assert result == (
        "Failed:\nt's statement holds a string, whose text could read as part of the "
        "statement. State a maths claim with no string in it.\nLean's output:\n"
        "Build completed successfully."
    )


async def test_a_statement_lean_wraps_onto_several_lines_passes_listed_on_one(
    monkeypatch: pytest.MonkeyPatch,
):
    four = "(@OfNat.ofNat Nat (nat_lit 4) (instOfNatNat (nat_lit 4)))"
    _script(
        monkeypatch,
        declarations=json.dumps([_theorem("four", f"@Eq Nat\n  {four}\n  {four}")]),
    )

    [result] = await _check("")

    assert result.startswith("Passed: ")
    assert result.endswith(f"them:\nfour : @Eq Nat {four} {four}")


@pytest.mark.parametrize("character", ["\x1b", "\u2028", "\t"])
async def test_a_statement_with_a_character_that_cannot_be_printed_fails(
    monkeypatch: pytest.MonkeyPatch, character: str
):
    _script(
        monkeypatch,
        declarations=json.dumps([_theorem("t", f"True{character}")]),
    )

    [result] = await _check("")

    assert result.startswith(
        "Failed:\nA declaration's name or statement has a character that can't be "
        "printed.\n"
    )


async def test_a_pass_whose_theorems_take_more_than_the_output_limit_to_list_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    _script(monkeypatch, declarations=json.dumps([_theorem("long", "True" * 30)]))

    [result] = await _check("", lean_max_output_chars=100)

    assert result == (
        "Failed:\nThe theorems Lean proved take over 100 characters to list.\n"
        "Lean's output:\nBuild completed successfully."
    )


async def test_a_failed_check_gives_at_most_the_output_limit_of_reasons_and_output(
    monkeypatch: pytest.MonkeyPatch,
):
    _script(
        monkeypatch,
        build_output="x" * 200,
        declarations=json.dumps(
            [_theorem(f"t{n:02}", "True", ("bad",)) for n in range(20)]
        ),
    )

    [result] = await _check("", lean_max_output_chars=100)

    reasons = "\n".join(f"t{n:02} depends on bad." for n in range(20))
    assert result == f"Failed:\n{reasons[:100]}\nLean's output:\n{'x' * 100}"


async def test_a_sorry_lean_reports_past_the_output_limit_still_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    _script(
        monkeypatch,
        build_output="x" * 200 + "warning: declaration uses `sorry`",
        declarations=json.dumps([_theorem("t", "True")]),
    )

    [result] = await _check("", lean_max_output_chars=100)

    assert result == f"Failed:\nLean reports a sorry.\nLean's output:\n{'x' * 100}"


async def test_a_listing_that_is_no_list_reaches_the_model_cut_to_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
):
    _script(monkeypatch, declarations="y" * 200)

    [result] = await _check("", lean_max_output_chars=100)

    assert result == f"Axioms.lean printed no list of declarations: {'y' * 100}"


async def test_a_built_proof_over_the_olean_limit_never_reaches_the_checker(
    monkeypatch: pytest.MonkeyPatch,
):
    _script(monkeypatch, olean=b"o" * 101)

    [result] = await _check("", lean_max_olean_bytes=100)

    assert result == (
        "The built proof could not be handed to the checker: it is over 100 bytes"
    )


async def test_the_harness_reads_at_most_the_declarations_limit_of_the_listing(
    created: list[object],
):
    [result] = await _check(
        "import Mathlib\n\ntheorem two_add_two : 2 + 2 = 4 := by norm_num\n",
        lean_max_declarations_bytes=100,
    )

    assert result == "The proof's declarations take over 100 bytes to list."
