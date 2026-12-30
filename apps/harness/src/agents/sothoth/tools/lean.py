import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial, update_wrapper
from operator import attrgetter
from typing import Annotated
from uuid import UUID

from e2b import AsyncSandbox, CommandExitException, CommandResult, TimeoutException
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationError,
    create_model,
)

from src.clients.sandbox import BillSandbox, RunSandbox, open_sandbox
from src.clients.sandbox_templates import LEAN_BIN, LEAN_FILES, LEAN_PROJECT
from src.core.config import SandboxSettings

CHECKED = "/home/user/checked"
"""Where the checker sandbox takes the built Proof.olean"""

AXIOMS = (LEAN_FILES / "Axioms.lean").read_text()
"""Our program that lists a checked proof's declarations, which the harness hands the
checker sandbox with every proof, so it never runs an older copy"""

CHECK_ENV = (
    f"PATH={LEAN_BIN}:$PATH"
    " LEAN_PATH=$(printf '%s:' .lake/packages/*/.lake/build/lib/lean)" + CHECKED
)
"""The checks' environment: Lean on the path, and Lean's search path limited to
Mathlib's built packages and the built proof"""

NO_RENAMED_PART = r"(?!(.*\.)?[xu]_[0-9]+(\.|$))"
"""Rules out a name with a part such as x_1 or u_2, the form the check names
variables and universes in"""

STANDARD_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
"""The axioms Lean's own library rests on, the only ones a proof may depend on"""


class Declaration(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str
    """The declaration's full name, such as two_add_two"""

    theorem: bool
    """Whether the declaration is a theorem the file states, not one Lean made"""

    statement: Annotated[
        str, AfterValidator(lambda printed: re.sub(r" *\n *", " ", printed))
    ]
    """The declaration's type as Lean prints it on one line, with its variables named
    x_1, x_2, … and its universes u_1, u_2, …"""

    declared_in_file: tuple[str, ...]
    """The constants other than theorems that the declaration's type uses and the
    file itself declares"""

    theorems_in_file: tuple[str, ...]
    """The theorems that the declaration's type uses and the file itself declares"""

    uses_lean: bool
    """Whether the declaration's type uses a constant in the Lean namespace, Lean's
    metaprogramming data such as Name, Syntax and Expr"""

    uses_string: bool
    """Whether the declaration's type holds a string literal"""

    axioms: tuple[str, ...]
    """Every axiom the declaration depends on, as #print axioms lists them"""


def _verdict(build_output: str, declarations: list[Declaration], max_chars: int) -> str:
    """Whether a proof that built passes, with up to max_chars of the reasons it fails
    or the theorems it proves"""
    theorems = "\n".join(
        f"{declaration.name} : {declaration.statement}"
        for declaration in declarations
        if declaration.theorem
    )
    failures = [
        *(
            ["Lean reports a sorry."]
            if "declaration uses `sorry`" in build_output
            else []
        ),
        *(
            ["A declaration's name or statement has a character that can't be printed."]
            if any(
                not (declaration.name + declaration.statement).isprintable()
                for declaration in declarations
            )
            else []
        ),
        *(
            f"{declaration.name} is not a plain name. Name each theorem and its "
            "namespaces with ASCII letters, digits, _ and ' only, each starting with a "
            "letter and none x_ or u_ followed by digits only."
            for declaration in declarations
            if declaration.theorem
            and not re.fullmatch(
                NO_RENAMED_PART + r"[A-Za-z][A-Za-z0-9_']*(\.[A-Za-z][A-Za-z0-9_']*)*",
                declaration.name,
            )
        ),
        *(
            f"{declaration.name}'s statement uses a theorem of the file that is private "
            "or has a name that is not plain. Use no private theorem in a statement."
            for declaration in declarations
            if declaration.theorem
            and not all(
                re.fullmatch(
                    NO_RENAMED_PART
                    + r"[A-Za-z][A-Za-z0-9_']*(\.[A-Za-z_][A-Za-z0-9_']*)*",
                    name,
                )
                for name in declaration.theorems_in_file
            )
        ),
        *(
            f"{declaration.name}'s statement uses a constant from the Lean namespace, "
            "Lean's own metaprogramming types such as Name or Expr, which no maths "
            "claim needs. State a maths claim with no constant from the Lean namespace."
            for declaration in declarations
            if declaration.theorem and declaration.uses_lean
        ),
        *(
            f"{declaration.name}'s statement holds a string, whose text could read as "
            "part of the statement. State a maths claim with no string in it."
            for declaration in declarations
            if declaration.theorem and declaration.uses_string
        ),
        *(
            f"{declaration.name}'s statement is too long for Lean to print in full."
            for declaration in declarations
            if "⋯" in declaration.statement
        ),
        *(
            f"{declaration.name}'s statement uses "
            f"{', '.join(sorted(declaration.declared_in_file))}, which the file declares."
            for declaration in declarations
            if declaration.theorem and declaration.declared_in_file
        ),
        *(
            f"{declaration.name} depends on "
            f"{', '.join(sorted(set(declaration.axioms) - STANDARD_AXIOMS))}."
            for declaration in declarations
            if not STANDARD_AXIOMS.issuperset(declaration.axioms)
        ),
        *([] if theorems else ["The file states no theorem."]),
        *(
            [f"The theorems Lean proved take over {max_chars} characters to list."]
            if len(theorems) > max_chars
            else []
        ),
    ]
    if failures:
        return "\n".join(
            [
                "Failed:",
                "\n".join(failures)[:max_chars],
                "Lean's output:",
                build_output[:max_chars],
            ]
        )
    return (
        "Passed: lake build succeeded, Lean's kernel accepts the file, Lean reports no "
        "sorry, and every declaration depends on no axiom but propext, "
        "Classical.choice and Quot.sound. Lean proved these theorems, as it states "
        "them:\n" + theorems
    )


async def _start(sandbox: RunSandbox) -> AsyncSandbox:
    """sandbox, started on first use, failing as a tool error"""
    try:
        return await sandbox.start()
    except Exception as error:
        raise ToolException(f"A Lean sandbox could not start: {error}") from error


async def _run(sandbox: AsyncSandbox, command: str, timeout_s: int) -> CommandResult:
    """Runs command in the Lean project, failing as a tool error unless it exits"""
    try:
        return await sandbox.commands.run(command, cwd=LEAN_PROJECT, timeout=timeout_s)
    except CommandExitException as exited:
        return exited
    except TimeoutException as error:
        raise ToolException(f"{command} ran past {timeout_s} seconds") from error
    except Exception as error:
        raise ToolException(
            f"A Lean sandbox failed to run {command}: {error}"
        ) from error


async def _check_lean_proof(
    builder: RunSandbox,
    checker: RunSandbox,
    settings: SandboxSettings,
    lock: asyncio.Lock,
    source: str,
) -> str:
    """Checks a Lean 4 file with Mathlib against every rule prove-maths lists, and on a
    pass lists the theorems Lean proved"""
    async with lock:
        building = await _start(builder)
        try:
            await building.files.write(f"{LEAN_PROJECT}/Proof.lean", source)
        except Exception as error:
            raise ToolException(f"The proof could not be written: {error}") from error
        build = await _run(
            building, f"{LEAN_BIN}/lake build Proof", settings.command_timeout_s
        )
        output = build.stdout + build.stderr
        if build.exit_code != 0:
            return (
                f"Failed: lake build exited with code {build.exit_code}.\n"
                f"Lean's output:\n{output[: settings.lean_max_output_chars]}"
            )
        checking = await _start(checker)
        try:
            built = bytearray()
            async with await building.files.read(
                f"{LEAN_PROJECT}/.lake/build/lib/lean/Proof.olean", format="stream"
            ) as olean:
                async for chunk in olean:
                    built += chunk
                    if len(built) > settings.lean_max_olean_bytes:
                        raise ValueError(
                            f"it is over {settings.lean_max_olean_bytes} bytes"
                        )
            await checking.files.write(f"{CHECKED}/Proof.olean", bytes(built))
            await checking.files.write(f"{CHECKED}/Axioms.lean", AXIOMS)
        except Exception as error:
            raise ToolException(
                f"The built proof could not be handed to the checker: {error}"
            ) from error
        replay = await _run(
            checking,
            f"{CHECK_ENV} {LEAN_BIN}/leanchecker Proof",
            settings.command_timeout_s,
        )
        if replay.exit_code != 0:
            return (
                "Failed: Lean's kernel rejects the file when leanchecker checks it "
                f"again, exiting with code {replay.exit_code}.\n"
                "leanchecker's output:\n"
                f"{(replay.stdout + replay.stderr)[: settings.lean_max_output_chars]}"
            )
        axioms = await _run(
            checking,
            f"set -o pipefail; {CHECK_ENV} {LEAN_BIN}/lean --run {CHECKED}/Axioms.lean"
            f" {settings.lean_max_print_steps} {settings.lean_max_output_chars}"
            f" 2>&1 | head -c {settings.lean_max_declarations_bytes + 1}",
            settings.command_timeout_s,
        )
    if len(axioms.stdout.encode()) > settings.lean_max_declarations_bytes:
        raise ToolException(
            "The proof's declarations take over "
            f"{settings.lean_max_declarations_bytes} bytes to list."
        )
    listed = axioms.stdout[: settings.lean_max_output_chars]
    if axioms.exit_code != 0:
        raise ToolException(
            "The proof's axioms could not be listed, Axioms.lean exiting with code "
            f"{axioms.exit_code}: {listed}"
        )
    try:
        declarations = TypeAdapter(list[Declaration]).validate_json(axioms.stdout)
    except ValidationError as error:
        raise ToolException(
            f"Axioms.lean printed no list of declarations: {listed}"
        ) from error
    return _verdict(
        output,
        sorted(declarations, key=attrgetter("name")),
        settings.lean_max_output_chars,
    )


@asynccontextmanager
async def open_lean_proofs(
    settings: SandboxSettings,
    api_key: SecretStr,
    run_id: UUID,
    bill: BillSandbox,
    stops: list[asyncio.Task[None]] | None = None,
) -> AsyncIterator[BaseTool]:
    """Yields check_lean_proof for run_id, which builds proofs in one offline Lean
    sandbox and checks them in another that runs no proof's code; stops is
    open_sandbox's"""
    offline = settings.model_copy(update={"internet": False})
    lean_sandbox = partial(
        open_sandbox,
        offline,
        settings.lean_template,
        api_key,
        run_id,
        bill,
        stops=stops,
    )
    async with lean_sandbox() as builder, lean_sandbox() as checker:
        yield StructuredTool.from_function(
            coroutine=update_wrapper(
                partial(
                    _check_lean_proof,
                    builder,
                    checker,
                    settings,
                    asyncio.Lock(),
                ),
                _check_lean_proof,
            ),
            name="check_lean_proof",
            args_schema=create_model(
                "CheckLeanProofArgs",
                __config__=ConfigDict(extra="forbid"),
                source=(
                    str,
                    Field(
                        description="The whole Lean 4 file: import Mathlib, then the claim as a named theorem and its proof"
                    ),
                ),
            ),
            handle_tool_error=True,
        )
