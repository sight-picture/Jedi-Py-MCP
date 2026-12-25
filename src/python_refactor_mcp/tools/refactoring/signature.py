"""Signature change, parameter introduction, and restructure tools."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from python_refactor_mcp.models import RefactorResult, SignatureOperation, TextEdit

from .helpers import post_apply_diagnostics
from .rename import ensure_renameable
from .signature_annotations import restore_signature_metadata

if TYPE_CHECKING:
    from python_refactor_mcp.backends.pyright_lsp import PyrightLSPClient
    from python_refactor_mcp.backends.rope_backend import RopeBackend


async def change_signature(
    pyright: PyrightLSPClient,
    rope: RopeBackend,
    file_path: str,
    line: int,
    character: int,
    operations: list[SignatureOperation],
    apply: bool = False,
) -> RefactorResult:
    """Apply ordered signature operations and update call sites.

    rope re-emits the parameter list without type annotations on several
    operations; a LibCST post-pass re-attaches the dropped annotations on the
    definition before the edits are written. The backend plans, runs this
    correction and writes (with rollback, only when ``apply`` is set) as one
    operation.
    """
    await ensure_renameable(pyright, file_path, line, character)
    target = str(Path(file_path).resolve())

    def _restore_annotations(edits: list[TextEdit]) -> list[TextEdit]:
        corrected: list[TextEdit] = []
        for edit in edits:
            if str(Path(edit.file_path).resolve()) == target:
                # Lazily read the original only when there is a definition-file edit.
                original_src = Path(edit.file_path).read_text(encoding="utf-8")
                fixed = restore_signature_metadata(original_src, edit.new_text, line, character, operations)
                corrected.append(edit.model_copy(update={"new_text": fixed}) if fixed != edit.new_text else edit)
            else:
                corrected.append(edit)
        return corrected

    result = await rope.change_signature(file_path, line, character, operations, apply, _restore_annotations)
    return await post_apply_diagnostics(pyright, result)


async def introduce_parameter(
    pyright: PyrightLSPClient,
    rope: RopeBackend,
    file_path: str,
    line: int,
    character: int,
    parameter_name: str,
    default_value: str,
    apply: bool = False,
) -> RefactorResult:
    """Introduce a parameter and optionally apply edits on disk."""
    result = await rope.introduce_parameter(
        file_path,
        line,
        character,
        parameter_name,
        default_value,
        apply,
    )
    return await post_apply_diagnostics(pyright, result)


async def restructure(
    pyright: PyrightLSPClient,
    rope: RopeBackend,
    pattern: str,
    goal: str,
    checks: dict[str, str] | None = None,
    imports: list[str] | None = None,
    file_path: str | None = None,
    apply: bool = False,
) -> RefactorResult:
    """Run Rope restructure (structural replace) with optional scope filters."""
    result = await rope.restructure(pattern, goal, checks, imports, file_path, apply)
    return await post_apply_diagnostics(pyright, result)
