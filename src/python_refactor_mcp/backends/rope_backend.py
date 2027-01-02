"""rope backend implementation for mutation-oriented refactoring operations."""

from __future__ import annotations

import ast
import copy
import io
import logging
import os
import sys
import time
import tokenize
import unicodedata
import warnings
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

from rope.base import worder  # type: ignore[import-untyped]
from rope.base.change import (  # type: ignore[import-untyped]
    ChangeContents,
    ChangeSet,
    CreateResource,
    MoveResource,
    RemoveResource,
)
from rope.base.codeanalyze import ChangeCollector  # type: ignore[import-untyped]
from rope.base.exceptions import RefactoringError as RopeRefactoringError  # type: ignore[import-untyped]
from rope.base.project import Project  # type: ignore[import-untyped]
from rope.base.resources import File, Resource  # type: ignore[import-untyped]
from rope.contrib import generate as rope_generate  # type: ignore[import-untyped]
from rope.contrib.autoimport.sqlite import AutoImport  # type: ignore[import-untyped]
from rope.contrib.finderrors import find_errors as _rope_find_errors  # type: ignore[import-untyped]
from rope.refactor.change_signature import (  # type: ignore[import-untyped]
    ArgumentAdder,
    ArgumentDefaultInliner,
    ArgumentNormalizer,
    ArgumentRemover,
    ArgumentReorderer,
    ChangeSignature,
)
from rope.refactor.encapsulate_field import EncapsulateField  # type: ignore[import-untyped]
from rope.refactor.extract import ExtractMethod, ExtractVariable  # type: ignore[import-untyped]
from rope.refactor.functionutils import DefinitionInfo  # type: ignore[import-untyped]
from rope.refactor.importutils import ImportOrganizer  # type: ignore[import-untyped]
from rope.refactor.inline import create_inline  # type: ignore[import-untyped]
from rope.refactor.introduce_factory import IntroduceFactory  # type: ignore[import-untyped]
from rope.refactor.introduce_parameter import IntroduceParameter  # type: ignore[import-untyped]
from rope.refactor.localtofield import LocalToField  # type: ignore[import-untyped]
from rope.refactor.method_object import MethodObject  # type: ignore[import-untyped]
from rope.refactor.move import create_move  # type: ignore[import-untyped]
from rope.refactor.occurrences import create_finder  # type: ignore[import-untyped]
from rope.refactor.patchedast import MismatchedTokenError  # type: ignore[import-untyped]
from rope.refactor.restructure import Restructure  # type: ignore[import-untyped]
from rope.refactor.sourceutils import get_body_region  # type: ignore[import-untyped]
from rope.refactor.topackage import ModuleToPackage  # type: ignore[import-untyped]
from rope.refactor.usefunction import UseFunction  # type: ignore[import-untyped]

from python_refactor_mcp.backends._threading import caller_abandoned, run_in_thread
from python_refactor_mcp.backends.rope_project import (
    RecordedBytes,
    WorkspaceFixModuleNames,
    WorkspaceProject,
    WorkspaceRename,
    basic_changes,
    decoded,
    is_within,
    relocated,
    require_free_destinations,
    rewind,
)
from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.errors import RopeError, ToolInputError
from python_refactor_mcp.models import (
    FileOperation,
    HistoryEntry,
    Position,
    Range,
    RefactorResult,
    SignatureOperation,
    TextEdit,
)
from python_refactor_mcp.util.def_headers import (
    append_parameter,
    definition_name_position,
    parameter_def_at,
    restore_headers,
)
from python_refactor_mcp.util.diff import (
    apply_text_edits,
    apply_text_edits_atomically,
    write_atomic,
    write_bytes_atomic,
)
from python_refactor_mcp.util.file_filter import python_files
from python_refactor_mcp.util.param_rename import (
    function_ordinal,
    rename_parameter_bindings,
    require_other_definitions_untouched,
)
from python_refactor_mcp.util.paths import normalize_path
from python_refactor_mcp.util.shared import end_position_for_content as _end_position_for_content
from python_refactor_mcp.util.shared import require_local_path, validate_identifier

_LOGGER = logging.getLogger(__name__)
_DEFAULT_ROPE_TIMEOUT = 30.0
# Kinds accepted by rope.contrib.generate.create_generate.
_GENERATE_KINDS = ("class", "function", "variable", "module", "package")

# Bounded set of position-based refactorings that may participate in a
# ``refactor_transaction``. Each maps to a rope primitive that yields a
# ``ChangeSet`` (see ``RopeBackend._build_step_changes``). Kept explicit so an
# unknown tool name fails with a structured error instead of a generic dispatch.
TRANSACTION_TOOLS: tuple[str, ...] = (
    "rename_symbol",
    "extract_method",
    "extract_variable",
    "inline_variable",
    "inline_method",
)


def _absolute_path(path: str) -> str:
    """Return normalized absolute path string."""
    return normalize_path(path)


def _universal_newlines(text: str) -> str:
    """Return *text* as a universal-newline read would, to compare it whatever its newline style."""
    return io.StringIO(text, newline=None).read()


def _path_key(path: str) -> str:
    """Return the key under which a path is tracked: case-folded where the filesystem is."""
    return os.path.normcase(os.path.normpath(path))


def _changed_since_recorded(entries: Sequence[Any]) -> list[str]:
    """Return the paths that make undoing the history *entries* unsafe; empty when it is safe.

    Undo writes back each change's earlier text, moves resources back and removes created
    folders with their whole tree. That destroys nothing only while every file still holds
    what the entries left there (between two entries too), every moved or created path is
    still there, every moved-from or removed path is free inside a folder that still exists,
    and every created folder holds only what the entries put in it. A missing path would
    otherwise fail the undo part way through. Redo passes :func:`_inverse_changes`.
    """
    expected: dict[str, str] = {}
    created: dict[str, Any] = {}  # created folder -> the rope project that owns it
    placed: set[str] = set()
    vacated: set[str] = set()
    unsafe: list[str] = []
    for leaf in (leaf for entry in entries for leaf in basic_changes(entry)):
        path = _path_key(leaf.resource.real_path)
        if isinstance(leaf, ChangeContents):
            if path in expected and _universal_newlines(cast(str, leaf.old_contents)) != expected[path]:
                unsafe.append(path)
            expected[path] = _universal_newlines(leaf.new_contents)
        elif isinstance(leaf, CreateResource):
            vacated = {old for old in vacated if not is_within(old, path)}
            placed.add(path)
            if leaf.resource.is_folder():
                created[path] = leaf.resource.project
            else:
                expected[path] = ""
        elif isinstance(leaf, MoveResource):
            target = _path_key(leaf.new_resource.real_path)
            vacated = {old for old in vacated if not is_within(old, target)}
            expected = {relocated(key, path, target): text for key, text in expected.items()}
            created = {relocated(key, path, target): owner for key, owner in created.items()}
            placed = {relocated(key, path, target) for key in placed} | {target}
            vacated = {relocated(old, path, target) for old in vacated}
            if path != target:  # equal keys are a case-only rename: nothing was vacated
                vacated.add(path)
        elif isinstance(leaf, RemoveResource):
            expected = {key: text for key, text in expected.items() if not is_within(key, path)}
            created = {key: owner for key, owner in created.items() if not is_within(key, path)}
            placed = {key for key in placed if not is_within(key, path)}
            vacated = {old for old in vacated if not is_within(old, path)} | {path}

    for path, text in expected.items():
        file = Path(path)
        if not file.is_file() or decoded(file.read_bytes()) != text:
            unsafe.append(path)
    unsafe.extend(path for path in placed if not os.path.exists(path))
    # Undoing a move needs its source free and that source's folder present: paths are
    # tracked at their current place, so a folder that history moved is found there.
    unsafe.extend(path for path in vacated if os.path.exists(path) or not os.path.isdir(os.path.dirname(path)))
    for folder, project in created.items():
        unsafe.extend(_unrecorded_entries(folder, project, created, placed))
    return sorted(set(unsafe))


def _raise_unless_gone(error: OSError) -> None:
    """Fail a walk on an unlistable folder; a folder that is gone holds nothing to lose.

    ``os.walk`` otherwise skips it, and the revert safety check would pass on contents
    it never saw. A missing created folder is reported by the ``placed`` check.
    """
    if not isinstance(error, (FileNotFoundError, NotADirectoryError)):
        raise error


def _unrecorded_entries(folder: str, project: Any, created: dict[str, Any], placed: set[str]) -> list[str]:
    """Return what removing the created *folder* would delete that history did not put there.

    Rope-ignored resources and ``__pycache__`` are expendable. A moved-in folder is moved
    back whole before the removal, so it is not entered.
    """
    root = project.root.real_path
    found: list[str] = []
    for current, folders, files in os.walk(folder, onerror=_raise_unless_gone):
        enter: list[str] = []
        for name in folders + files:
            child = os.path.join(current, name)
            relative = os.path.relpath(child, root).replace("\\", "/")
            is_folder = name in folders
            resource = project.get_folder(relative) if is_folder else project.get_file(relative)
            if name == "__pycache__" or project.is_ignored(resource):
                continue
            key = _path_key(child)
            if is_folder and key in created:
                enter.append(name)
            elif key not in placed:
                found.append(key)
        folders[:] = enter
    return found


def _inverse_changes(entries: Sequence[Any]) -> list[Any]:
    """Return the changes that reverse *entries*, given in the order they are about to run.

    Redoing entries is safe exactly when undoing their inverse is. rope cannot undo a
    removal, so no undone entry holds one.
    """
    inverse: list[Any] = []
    for leaf in reversed([leaf for entry in entries for leaf in basic_changes(entry)]):
        if isinstance(leaf, ChangeContents):
            inverse.append(ChangeContents(leaf.resource, leaf.old_contents, leaf.new_contents))
        elif isinstance(leaf, MoveResource):
            inverse.append(MoveResource(leaf.new_resource, leaf.resource.path, exact=True))
        else:
            inverse.append(RemoveResource(leaf.resource))
    return inverse


def _require_unchanged(entries: Sequence[Any], tool: str, outcome: str, remedy: str) -> None:
    """Refuse *tool* before it writes anything when undoing *entries* would destroy later work."""
    unsafe = _changed_since_recorded(entries)
    if unsafe:
        raise ToolInputError(
            f"{tool}: changed outside the recorded refactorings: {', '.join(unsafe[:5])}"
            f"{f' and {len(unsafe) - 5} more' if len(unsafe) > 5 else ''}; nothing was {outcome}. {remedy}"
        )


def _missing_operation_field(op_name: str, field: str, position: int) -> ToolInputError:
    """Build the caller-input error for a ``change_signature`` operation missing *field*."""
    return ToolInputError(
        f"change_signature {op_name} operation requires {field} "
        f"(parameter: operations[{position}].{field})"
    )


def _build_add(op: SignatureOperation, position: int) -> list[object]:
    if op.index is None:
        raise _missing_operation_field("add", "index", position)
    if not op.name:
        raise _missing_operation_field("add", "name", position)
    return [ArgumentAdder(op.index, op.name, default=op.default)]


def _build_remove(op: SignatureOperation, position: int) -> list[object]:
    if op.index is None:
        raise _missing_operation_field("remove", "index", position)
    return [ArgumentRemover(op.index)]


def _build_reorder(op: SignatureOperation, position: int) -> list[object]:
    if not op.new_order:
        raise _missing_operation_field("reorder", "new_order", position)
    return [ArgumentReorderer(op.new_order)]


def _build_inline_default(op: SignatureOperation, position: int) -> list[object]:
    if op.index is None:
        raise _missing_operation_field("inline_default", "index", position)
    inliner = ArgumentDefaultInliner(op.index)
    # rope's constructor leaves ``remove`` False, which inlines the default at
    # call sites but keeps it on the definition; the tool contract removes it.
    inliner.remove = True
    return [inliner]


def _build_normalize(op: SignatureOperation, position: int) -> list[object]:
    return [ArgumentNormalizer()]


class _ArgumentRenamer:
    """rope changer that renames one parameter in place.

    rope ships no rename changer; a remover plus an adder deletes the parameter,
    so every call-site argument for it and its default are lost. This changer
    keeps the parameter's position and default (``default`` replaces it when
    given) and moves its call-site argument to the new name. Callers validate the
    index and name first (``_simulate_signature_operations``). rope never edits
    the function body; ``rename_parameter_bindings`` does. rope changers are
    duck-typed: ``change_definition_info`` and ``change_argument_mapping``.
    """

    def __init__(self, index: int, new_name: str, default: str | None) -> None:
        self.index = index
        self.new_name = new_name
        self.default = default

    def change_definition_info(self, definition_info: Any) -> None:
        args = definition_info.args_with_defaults
        old_default = args[self.index][1]
        args[self.index] = (self.new_name, self.default if self.default is not None else old_default)

    def change_argument_mapping(self, definition_info: Any, argument_mapping: Any) -> None:
        old_name = definition_info.args_with_defaults[self.index][0]
        param_dict = argument_mapping.param_dict
        if old_name in param_dict:
            param_dict[self.new_name] = param_dict.pop(old_name)


def _build_rename(op: SignatureOperation, position: int) -> list[object]:
    if op.index is None:
        raise _missing_operation_field("rename", "index", position)
    if not op.new_name:
        raise _missing_operation_field("rename", "new_name", position)
    return [_ArgumentRenamer(op.index, op.new_name, op.default)]


_OP_DISPATCH: dict[str, Callable[[SignatureOperation, int], list[object]]] = {
    "add": _build_add,
    "remove": _build_remove,
    "reorder": _build_reorder,
    "inline_default": _build_inline_default,
    "normalize": _build_normalize,
    "rename": _build_rename,
}


def _build_operation_changers(operations: list[SignatureOperation]) -> list[list[object]]:
    """Map each signature operation descriptor to its rope changer objects."""
    built: list[list[object]] = []
    for position, operation in enumerate(operations):
        builder = _OP_DISPATCH.get(operation.op)
        if builder is None:
            raise ToolInputError(
                f"Unsupported change_signature operation: {operation.op!r}; expected one of "
                f"{', '.join(_OP_DISPATCH)} (parameter: operations[{position}].op)"
            )
        built.append(builder(operation, position))
    return built


def _separator_parameters_error(
    function_ast: ast.FunctionDef | ast.AsyncFunctionDef, tool: str
) -> ToolInputError | None:
    """Explain why rope cannot re-emit a header with keyword-only or positional-only parameters, or return ``None``.

    rope's ``DefinitionInfo`` has no representation for the ``*`` and ``/``
    separators. For keyword-only parameters it emits an unparseable header
    (``def f(a, c, *)``), loses the parameters or fails with a generic error; for
    positional-only parameters it silently drops the ``/``, which makes them
    callable by keyword.
    """
    arguments = function_ast.args
    if arguments.kwonlyargs:
        kind, separator = "keyword-only", "*"
    elif arguments.posonlyargs:
        kind, separator = "positional-only", "/"
    else:
        return None
    return ToolInputError(
        f"{tool} does not support functions with {kind} parameters: rope cannot rewrite their "
        f"header (it has no representation for the `{separator}` separator) (parameter: line)"
    )


def _positional_parameters(function_ast: ast.FunctionDef) -> list[tuple[str, str | None]]:
    """Return ``(name, default source)`` for the positional parameters of *function_ast*.

    The definition's AST is the source of truth for which parameters have a
    default (rope's ``DefinitionInfo.read`` shifts the defaults before ``*args``).
    ``change_signature`` refuses targets with ``*args``, keyword-only or
    positional-only parameters before this walk, so only ``args`` remains.
    """
    arguments = function_ast.args
    defaults: list[str | None] = [None] * (len(arguments.args) - len(arguments.defaults))
    defaults.extend(ast.unparse(default) for default in arguments.defaults)
    return [(parameter.arg, default) for parameter, default in zip(arguments.args, defaults, strict=True)]


def _simulate_signature_operations(
    definition_info: Any,
    function_ast: ast.FunctionDef,
    operations: list[SignatureOperation],
    changers_by_operation: list[list[object]],
) -> dict[str, str]:
    """Validate the operations and return which original parameters end up renamed.

    ``definition_info`` is rope's ``DefinitionInfo`` for the original
    definition (``self`` included for methods); its parameter list is replaced
    by the one read from ``function_ast`` (see ``_positional_parameters``). A
    copy is walked through the same changers rope will run, in order, so each
    operation is checked against the signature the earlier operations actually
    leave. ``inline_default``: the index is in range, the target has a default,
    and no earlier parameter keeps one (removing the default would place a
    required parameter after a defaulted one). ``rename``: the index is in
    range, the new name is a valid identifier no other parameter uses, and an
    explicit ``default`` is not followed by a required parameter. ``reorder``:
    ``new_order`` is a permutation of the parameter indexes. After the walk the
    final signature must not hold a required parameter after a defaulted one
    (``add`` and ``reorder`` can cause it); only the final signature is checked,
    because rope emits only that. Violations raise ``ToolInputError``.

    Returns ``{original name: final name}`` for every parameter whose name
    changed and that survives (a rename chain collapses; a removed parameter
    drops out).
    """
    state = copy.deepcopy(definition_info)
    state.args_with_defaults = _positional_parameters(function_ast)
    origin = {name: name for name, _default in state.args_with_defaults}
    # Per parameter: the position of the last add/reorder operation that placed it.
    placed_by: list[int | None] = [None] * len(state.args_with_defaults)
    for position, (operation, changers) in enumerate(zip(operations, changers_by_operation, strict=True)):
        names_before = [name for name, _default in state.args_with_defaults]
        if operation.op == "inline_default" and operation.index is not None:
            _check_inline_default(state.args_with_defaults, operation.index)
        if operation.op == "rename" and operation.index is not None and operation.new_name:
            _check_rename(names_before, operation, position)
        if operation.op == "reorder" and operation.new_order:
            _check_reorder(len(names_before), operation.new_order, position)
        for changer in changers:
            changer.change_definition_info(state)  # type: ignore[attr-defined]
        if operation.op == "add" and operation.index is not None:
            placed_by.insert(operation.index, position)
        elif operation.op == "remove" and operation.index is not None and operation.index < len(placed_by):
            del placed_by[operation.index]
        elif operation.op == "reorder" and operation.new_order:
            placed_by = [
                placed_by[source] if source == slot else position
                for slot, source in enumerate(operation.new_order)
            ]
        if operation.index is None or operation.index >= len(names_before):
            continue
        if operation.op == "rename" and operation.new_name:
            current = names_before[operation.index]
            if operation.new_name != current:
                origin[operation.new_name] = origin.pop(current)
            _check_rename_default(state.args_with_defaults, operation, position)
        elif operation.op == "remove":
            origin.pop(names_before[operation.index], None)
    _check_default_order(state.args_with_defaults, placed_by, operations)
    return {orig: final for final, orig in origin.items() if orig != final}


def _first_required_after(args: Sequence[tuple[str, str | None]], index: int) -> int | None:
    """Index of the first parameter without a default after *index*, if any."""
    return next((i for i in range(index + 1, len(args)) if args[i][1] is None), None)


def _check_default_order(
    args: Sequence[tuple[str, str | None]],
    placed_by: Sequence[int | None],
    operations: Sequence[SignatureOperation],
) -> None:
    """Raise ``ToolInputError`` when the final signature has a required parameter after a defaulted one.

    The failure is attributed to the last ``add``/``reorder`` operation that
    placed either parameter, the operation the caller has to change.
    """
    for defaulted, (default_name, default) in enumerate(args):
        required = _first_required_after(args, defaulted) if default is not None else None
        if required is None:
            continue
        culprits = [p for p in (placed_by[defaulted], placed_by[required]) if p is not None]
        position = max(culprits, default=None)
        required_name = args[required][0]
        reason = f"leaves required parameter {required_name!r} after defaulted parameter {default_name!r}"
        if position is None:
            raise ToolInputError(f"change_signature operations {reason} (parameter: operations)")
        op = operations[position].op
        field = "new_order" if op == "reorder" else "default"
        raise ToolInputError(
            f"change_signature {op} operation {reason}: give the parameter a default or place it "
            f"before every defaulted parameter (parameter: operations[{position}].{field})"
        )


def _check_reorder(count: int, new_order: Sequence[int], position: int) -> None:
    """Raise ``ToolInputError`` unless *new_order* is a permutation of ``range(count)``.

    rope writes ``def f(a, a)`` for a duplicate index and silently drops a
    parameter for a short list.
    """
    if sorted(new_order) != list(range(count)):
        raise ToolInputError(
            f"reorder new_order must be a permutation of 0..{count - 1} (one index per parameter, "
            f"each used once) (parameter: operations[{position}].new_order)"
        )


def _check_rename(names: Sequence[str], operation: SignatureOperation, position: int) -> None:
    """Raise ``ToolInputError`` for a rename target rope or the body pass cannot honour."""
    assert operation.index is not None
    assert operation.new_name is not None
    if operation.index >= len(names):
        raise ToolInputError(
            f"index {operation.index} is out of range for rename: the target has {len(names)} "
            f"parameter(s) (parameter: operations[{position}].index)"
        )
    validate_identifier(operation.new_name, f"operations[{position}].new_name")
    others = [name for i, name in enumerate(names) if i != operation.index]
    if operation.new_name in others:
        raise ToolInputError(
            f"cannot rename to {operation.new_name!r}: another parameter already has that name "
            f"(parameter: operations[{position}].new_name)"
        )


def _check_rename_default(
    args: Sequence[tuple[str, str | None]], operation: SignatureOperation, position: int
) -> None:
    """An explicit rename ``default`` must not be followed by a required parameter."""
    assert operation.index is not None
    if operation.default is not None and _first_required_after(args, operation.index) is not None:
        raise ToolInputError(
            f"cannot give parameter {args[operation.index][0]!r} a default: a later parameter has no "
            "default, so the signature would place a required parameter after a defaulted one "
            f"(parameter: operations[{position}].default)"
        )


def _check_inline_default(args: Sequence[tuple[str, str | None]], index: int) -> None:
    """Raise ``ToolInputError`` when inlining the default at *index* would be invalid."""
    if not 0 <= index < len(args):
        raise ToolInputError(
            f"index {index} is out of range for inline_default: the target has {len(args)} "
            "parameter(s) (parameter: index)"
        )
    if args[index][1] is None:
        raise ToolInputError(f"index {index} has no default value to inline (parameter: index)")
    preceding = [str(i) for i, (_name, default) in enumerate(args[:index]) if default is not None]
    if preceding:
        raise ToolInputError(
            f"cannot inline the default at index {index}: earlier parameter(s) at index "
            f"{', '.join(preceding)} keep a default, so removing it would place a "
            "required parameter after a defaulted one (parameter: index)"
        )


_MAX_REPORTED_SITES = 5


def _report_sites(sites: Sequence[str]) -> str:
    """Join up to ``_MAX_REPORTED_SITES`` ``path:line`` sites, counting the rest."""
    shown = ", ".join(sites[:_MAX_REPORTED_SITES])
    hidden = len(sites) - _MAX_REPORTED_SITES
    return f"{shown} and {hidden} more" if hidden > 0 else shown


def _workspace_sources(project: Project) -> list[tuple[str, str]]:
    """``(workspace-relative path, text)`` of every Python file rope searches; unreadable files are skipped."""
    sources: list[tuple[str, str]] = []
    for resource in project.get_python_files():
        if not isinstance(resource, File):
            continue
        try:
            sources.append((resource.path, resource.read()))
        except (OSError, UnicodeError):
            continue
    return sources


def _non_nfkc_identifier_error(
    operation: str, project: Project, *other_projects: Project
) -> ToolInputError | None:
    """Explain a rope ``MismatchedTokenError`` by locating non-NFKC identifiers, or return ``None``.

    ``ast.parse`` NFKC-normalises identifiers, so rope's patched AST cannot match
    the normalised name against the raw source token. rope fails only for the
    modules it patches, so no static scan could decide up front; this runs after
    rope failed and only names the cause when it finds one (a different cause of
    the same exception is re-raised by the caller, unchanged). Sites of
    *other_projects* carry their project root; those of *project* are relative.
    """
    sources = _workspace_sources(project)
    for other in other_projects:
        sources.extend(
            (Path(other.root.real_path, path).as_posix(), text) for path, text in _workspace_sources(other)
        )
    sites: list[str] = []
    for path, text in sources:
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
        except (tokenize.TokenError, SyntaxError):
            continue
        sites.extend(
            f"{path}:{token.start[0]}"
            for token in tokens
            if token.type == tokenize.NAME and unicodedata.normalize("NFKC", token.string) != token.string
        )
    if not sites:
        return None
    return ToolInputError(
        f"{operation}: rope cannot match non-NFKC identifiers in a module it parses ({_report_sites(sites)}); "
        "use the NFKC spelling (unicodedata.normalize(\"NFKC\", name))"
    )


def _double_star_call_error(project: Project, names: set[str]) -> ToolInputError | None:
    """Explain a rope ``AssertionError`` by locating ``**`` calls to *names*, or return ``None``.

    rope asserts that every keyword of a call it rewrites has a name; ``f(**d)``
    has none. The attribution is by callee name only (rope's own resolution is
    not reproduced), so it can name a call to an unrelated function of the same
    name, or a different assertion can be mislabelled when such a call exists;
    it runs only after rope failed and nothing was written.
    """
    sites: list[str] = []
    for path, text in _workspace_sources(project):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not any(keyword.arg is None for keyword in node.keywords):
                continue
            callee = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            if callee in names:
                sites.append(f"{path}:{node.lineno}")
    if not sites:
        return None
    return ToolInputError(
        f"change_signature cannot rewrite call sites that pass **kwargs to the target ({_report_sites(sites)}); "
        "pass the arguments explicitly (parameter: line)"
    )


def _require_compilable(source: str, tool: str) -> None:
    """Refuse (``ToolInputError``) a refactored module that does not compile."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            # dont_inherit: this module's own ``from __future__`` flags must not leak in.
            compile(source.removeprefix("\ufeff"), "<refactored>", "exec", dont_inherit=True)
        except SyntaxError as exc:
            raise ToolInputError(
                f"{tool} refused: the result does not compile ({exc.msg}, line {exc.lineno}) (parameter: line)"
            ) from exc


def _inline_target_error(
    function_ast: ast.FunctionDef | ast.AsyncFunctionDef, tool: str
) -> ToolInputError | None:
    """Explain why rope cannot inline a parameter of *function_ast*, or return ``None``."""
    if function_ast.args.vararg is not None:
        return ToolInputError(
            f"{tool} does not support functions with *args: rope cannot represent their signature "
            "(parameter: line)"
        )
    return _separator_parameters_error(function_ast, tool)


def _inline_changes(project: Project, resource: Resource, offset: int, tool: str) -> ChangeSet:
    """Plan rope's inline at *offset* for *tool*; every inline entry point goes through here.

    For a parameter, rope keeps it in the signature but rebuilds the header without
    annotations or type parameters, so the original headers are put back, and
    signatures rope cannot represent are refused. No result is returned unless it compiles.
    """
    source = cast(File, resource).read()
    try:
        refactoring: Any = create_inline(project, resource, offset)
    except RopeRefactoringError as exc:
        # rope does not resolve a keyword-only parameter at all.
        declaring = parameter_def_at(source, offset)
        if declaring is not None and (error := _inline_target_error(declaring, tool)) is not None:
            raise error from exc
        raise
    kind = refactoring.get_kind()
    is_parameter = kind == "parameter"
    if is_parameter:
        # The function rope rewrites; for a redefined name it can differ from the one declaring the parameter.
        resolved = refactoring.signature.pyname.get_object().get_ast()
        if (error := _inline_target_error(resolved, tool)) is not None:
            raise error
        declaring = parameter_def_at(source, offset)
        if declaring is not None and declaring.lineno != resolved.lineno:
            raise ToolInputError(
                f"{tool} cannot tell apart definitions with the same name: the position is in the "
                f"definition on line {declaring.lineno} but rope resolves the one on line "
                f"{resolved.lineno} (parameter: line)"
            )
    changes: ChangeSet = refactoring.get_changes()
    for change in basic_changes(changes):
        if isinstance(change, ChangeContents):
            if is_parameter:
                change.new_contents = restore_headers(change.resource.read(), change.new_contents)
            _require_compilable(change.new_contents, tool)
    # Substituting the body loses the coroutine or async iterator even when the result compiles.
    if kind == "method" and isinstance(refactoring.pyfunction.get_ast(), ast.AsyncFunctionDef):
        raise ToolInputError(f"{tool} cannot safely inline an async function body (parameter: line)")
    return changes


def _introduce_parameter_changes(
    project: Project, resource: Resource, offset: int, name: str, default_value: str
) -> ChangeSet:
    """Plan adding parameter *name* to the function around *offset* without re-emitting its header.

    The parameter is inserted into the header text and the body expressions rope finds
    for the selection are replaced. An empty *default_value* uses the selected expression.
    """
    validate_identifier(name, "parameter_name")
    refactoring = IntroduceParameter(project, resource, offset)
    source = cast(File, resource).read()
    value = default_value or worder.Worder(source).get_primary_at(offset)
    try:
        # The newline stops a trailing comment from swallowing the closing parenthesis.
        call: Any = ast.parse(f"f({name}={value}\n)", mode="eval").body
    except SyntaxError:
        call = None
    if not isinstance(call, ast.Call) or call.args or [keyword.arg for keyword in call.keywords] != [name]:
        raise ToolInputError(f"'{value}' is not a single expression (parameter: default_value)")
    function: Any = refactoring.pyfunction
    at, inserted, colon = append_parameter(source, function.get_ast().lineno, f"{name}={value}")
    collector = ChangeCollector(source)
    collector.add_change(at, at, inserted)
    body_start, body_end = get_body_region(function)
    # On a one-liner rope starts the body after the first colon, which can be inside the header.
    body_start = max(body_start, colon + 1)
    finder = create_finder(project, refactoring.name, refactoring.pyname)
    for occurrence in finder.find_occurrences(resource=resource):
        start, end = occurrence.get_primary_range()
        if body_start <= start < body_end:
            collector.add_change(start, end, name)
    changed = cast(str, collector.get_changed())
    _require_compilable(changed, "introduce_parameter")
    changes = ChangeSet(f"Introduce parameter <{name}>")
    changes.add_change(ChangeContents(resource, changed))
    return changes


def _definition_module_change(changes: ChangeSet, resource: Resource) -> ChangeContents | None:
    """Return rope's change to the module at *resource*, or ``None`` when rope did not change it."""
    return next(
        (
            change
            for change in basic_changes(changes)
            if isinstance(change, ChangeContents) and change.resource.path == resource.path
        ),
        None,
    )


def _definition_site(pyfunction: Any) -> tuple[Resource, str, int]:
    """Locate a ``def`` target: its module resource, the module text and its ordinal among all defs."""
    function_ast = pyfunction.get_ast()
    resource = pyfunction.get_module().get_resource()
    if not isinstance(function_ast, ast.FunctionDef) or resource is None:
        raise ToolInputError(
            "change_signature is supported on functions defined in a workspace file with def "
            "(parameter: line)"
        )
    source = resource.read()
    return resource, source, function_ordinal(source, function_ast.lineno, function_ast.name)


def _require_single_definition(changes: ChangeSet, pyfunction: Any) -> None:
    """Refuse (``ToolInputError``) when rope also rewrote another definition with the target's name.

    Runs for every operation on rope's result, before anything is applied, so a
    refusal leaves every file untouched.
    """
    resource, source, ordinal = _definition_site(pyfunction)
    change = _definition_module_change(changes, resource)
    if change is not None:
        require_other_definitions_untouched(source, change.new_contents, ordinal)


def _rename_parameter_bodies(changes: ChangeSet, pyfunction: Any, renames: dict[str, str]) -> None:
    """Rename the body bindings of renamed parameters in the definition module's rope change.

    rope rewrites the header and the call sites but never the body. The pass
    refuses (``ToolInputError``) unless it can prove the rewrite equivalent, and
    runs before anything is applied, so a refusal leaves every file untouched.
    """
    resource, source, ordinal = _definition_site(pyfunction)
    change = _definition_module_change(changes, resource)
    if change is None:
        raise RopeError("rope produced no edit for the function definition.")
    change.new_contents = rename_parameter_bindings(change.new_contents, ordinal, renames, original=source)


def _log_close_failure(closing: Future[None]) -> None:
    """Report a failed deferred close; ``close()`` had already returned."""
    if (failure := closing.exception()) is not None:
        _LOGGER.warning("Rope close failed", exc_info=failure)


def _build_autoimport(project: Project) -> AutoImport:
    """Build an in-memory AutoImport cache of the project's files in-process.

    Rope 1.14's ``AutoImport.generate_cache`` always runs a CPU-wide
    ``ProcessPoolExecutor``; its workers orphan when the server is killed.
    ``update_resource`` indexes one file in the current process, so the cache is
    built serially with no pool. The fresh in-memory database needs none of
    ``generate_cache``'s stale-package cleanup.
    """
    autoimport = AutoImport(project, memory=True)  # pyright: ignore[reportGeneralTypeIssues]
    try:
        for resource in project.get_python_files():
            autoimport.update_resource(resource, commit=False)
        autoimport.connection.commit()
    except BaseException:
        autoimport.close()
        raise
    return autoimport


class RopeBackend:
    """rope refactoring backend used for code edits and apply workflows."""

    def __init__(self, config: ServerConfig) -> None:
        """Initialize backend config and deferred rope project state."""
        self._config = config
        self._project: Project | None = None
        self._autoimport: AutoImport | None = None
        # Set while a change stack is open: the history length at begin_change_stack and
        # the history limit to restore. Entries above the mark are the stack.
        self._stack_mark: int | None = None
        self._stack_history_limit = 0
        self._change_stack_originals = RecordedBytes()
        # A rope Project is not thread-safe: every operation on it, close included, runs
        # on this one thread in dispatch order (ADR 0016). Project, AutoImport and
        # change-stack state is read and written only there.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rope")
        self._closed = False
        raw = os.environ.get("ROPE_OPERATION_TIMEOUT_SECONDS", "")
        try:
            self._timeout = max(float(raw), 1.0) if raw else _DEFAULT_ROPE_TIMEOUT
        except ValueError:
            self._timeout = _DEFAULT_ROPE_TIMEOUT

    async def _dispatch[T](self, work: Callable[[], T], op_name: str) -> T:
        """Run rope *work* on this backend's thread; every rope operation goes through here.

        Operations run one at a time in dispatch order, each within a timeout that
        includes its wait for earlier ones. After :meth:`close`, a new or still-queued
        operation raises :class:`RopeError`.

        When rope cannot match a module's tokens, the non-NFKC identifiers that
        cause it are reported as :class:`ToolInputError`. Other failures are
        reported as :func:`run_in_thread` describes.
        """

        if self._closed:
            raise RopeError("rope backend is not initialized.")

        def _diagnosed() -> T:
            if self._closed:
                raise RopeError("rope backend is not initialized.")
            try:
                return work()
            except MismatchedTokenError as exc:
                operation = op_name.removeprefix("rope.")
                if (diagnosis := _non_nfkc_identifier_error(operation, self._require_project())) is None:
                    raise
                raise diagnosis from exc

        return await run_in_thread(
            _diagnosed,
            timeout=self._timeout,
            error_cls=RopeError,
            op_name=op_name,
            executor=self._executor,
            logger=_LOGGER,
        )

    def initialize(self) -> None:
        """Create rope project for the configured workspace root."""
        self._project = WorkspaceProject(
            str(self._config.workspace_root),
            **cast(Any, self._config.rope_prefs),
        )
        # The AutoImport cache is built lazily by ``autoimport_search`` via
        # ``_build_autoimport``; no process pool is spawned at startup.

    def close(self) -> None:
        """Refuse further operations and close rope resources behind the running one.

        Returns without waiting, so server teardown cannot hang on a stuck operation.
        The close is queued on the operation thread: it runs after the operation in
        progress, never under it, even once the event loop is gone. A failure is logged.
        Calling again does nothing.
        """
        if self._closed:
            return
        self._closed = True
        self._executor.submit(self._close_now).add_done_callback(_log_close_failure)
        self._executor.shutdown(wait=False)

    def _close_now(self) -> None:
        """Close the autoimport cache and the project. Runs on the operation thread."""
        try:
            autoimport = self._autoimport
            self._autoimport = None
            if autoimport is not None:
                autoimport.close()
        finally:
            if self._project is not None:
                self._project.close()
                self._project = None

    @property
    def is_ready(self) -> bool:
        """Whether the rope project accepts operations. Cheap, non-blocking."""
        return self._project is not None and not self._closed

    def _require_project(self) -> Project:
        """Return initialized rope project or raise backend error."""
        if self._project is None:
            raise RopeError("rope backend is not initialized.")
        return self._project

    def _resource_for_path(self, file_path: str, *, param: str = "file_path") -> Resource:
        """Resolve a rope resource from an absolute file path.

        ``param`` names the caller's parameter in the ``ToolInputError`` raised
        for a path outside the workspace root.
        """
        project = self._require_project()
        absolute = Path(file_path).resolve()
        try:
            relative = absolute.relative_to(self._config.workspace_root)
        except ValueError as exc:
            raise ToolInputError(
                f"Path is outside the workspace root: {file_path} (parameter: {param})"
            ) from exc
        # Rope expects forward-slash paths internally regardless of OS.
        return project.get_resource(str(relative).replace("\\", "/"))

    def _position_to_offset(
        self,
        file_path: str,
        line: int,
        character: int,
        *,
        prefix: str = "",
    ) -> int:
        """Convert a 0-based line/character position to rope offset.

        ``prefix`` qualifies the caller's parameter names in ``ToolInputError``
        messages (``"start_"`` -> ``start_line`` / ``start_character``).
        """
        line_param = f"{prefix}line"
        character_param = f"{prefix}character"
        if line < 0:
            raise ToolInputError(
                f"{line_param} must be non-negative (0-based); got {line} (parameter: {line_param})"
            )
        if character < 0:
            raise ToolInputError(
                f"{character_param} must be non-negative (0-based); got {character} "
                f"(parameter: {character_param})"
            )

        content = Path(file_path).read_text(encoding="utf-8")
        lines = content.splitlines(keepends=True)
        if not lines:
            lines = [""]

        if line >= len(lines):
            if line == len(lines) and character == 0:
                return len(content)
            raise ToolInputError(
                f"{line_param} {line} is out of range: the file has {len(lines)} line(s) "
                f"(parameter: {line_param})"
            )

        line_text = lines[line].rstrip("\r\n")
        if character > len(line_text):
            raise ToolInputError(
                f"{character_param} {character} is out of range for line {line}: the line has "
                f"{len(line_text)} character(s) (parameter: {character_param})"
            )

        return sum(len(chunk) for chunk in lines[:line]) + character

    def _workspace_path(self, resource: Resource) -> str:
        """Return the normalized absolute path of a rope resource.

        Uses rope's own path join: generated resources in the project root carry a
        leading ``/`` (``"/helpers.py"``) that ``Path`` joining would treat as absolute.
        """
        return _absolute_path(resource.real_path)

    def _changes_to_edits(self, changes: ChangeSet) -> list[TextEdit]:
        """Convert rope content changes into full-file replacement text edits.

        Resource creations, moves and removals are reported by
        ``_changes_to_file_operations`` instead. A change that has already run recorded
        the text it replaced, and its path may no longer exist, so the first recorded text
        of each path is used; otherwise the text is read from disk.
        """
        recorded: dict[str, str] = {}
        for change in basic_changes(changes):
            if isinstance(change, ChangeContents) and change.old_contents is not None:
                recorded.setdefault(self._workspace_path(change.resource), cast(str, change.old_contents))
        edits: list[TextEdit] = []
        for change in basic_changes(changes):
            if not isinstance(change, ChangeContents):
                continue
            absolute_file = self._workspace_path(change.resource)
            old_content = recorded.get(absolute_file)
            if old_content is None:
                old_content = Path(absolute_file).read_text(encoding="utf-8")
            if change.new_contents == old_content:
                # rope emits identity rewrites (e.g. ModuleToPackage) that change nothing.
                continue
            end = _end_position_for_content(old_content)
            edits.append(
                TextEdit(
                    file_path=absolute_file,
                    range=Range(
                        start=Position(line=0, character=0),
                        end=end,
                    ),
                    new_text=change.new_contents,
                )
            )
        return edits

    def _changes_to_file_operations(self, changes: ChangeSet) -> list[FileOperation]:
        """Convert rope resource creations, moves and removals into file operations."""
        operations: list[FileOperation] = []
        for change in basic_changes(changes):
            if isinstance(change, MoveResource):
                operations.append(FileOperation(
                    kind="move",
                    path=self._workspace_path(change.resource),
                    new_path=self._workspace_path(change.new_resource),
                ))
            elif isinstance(change, CreateResource):
                operations.append(FileOperation(
                    kind="create_folder" if change.resource.is_folder() else "create_file",
                    path=self._workspace_path(change.resource),
                ))
            elif isinstance(change, RemoveResource):
                operations.append(FileOperation(kind="remove", path=self._workspace_path(change.resource)))
        return operations

    def _files_after(self, changes: ChangeSet, edits: list[TextEdit]) -> list[str]:
        """Return the files a change set touches, at their paths after it runs.

        Walks rope's changes in order so an edited module that is later moved is
        reported at its destination, and removed resources drop out; folders are
        never listed.
        """
        edited = {edit.file_path for edit in edits}
        files: set[str] = set()
        for change in basic_changes(changes):
            if isinstance(change, ChangeContents):
                path = self._workspace_path(change.resource)
                if path in edited:
                    files.add(path)
            elif isinstance(change, MoveResource):
                source = self._workspace_path(change.resource)
                target = self._workspace_path(change.new_resource)
                files = {relocated(path, source, target) for path in files}
                if not change.new_resource.is_folder():
                    files.add(target)
            elif isinstance(change, CreateResource):
                if not change.resource.is_folder():
                    files.add(self._workspace_path(change.resource))
            elif isinstance(change, RemoveResource):
                removed = self._workspace_path(change.resource)
                files = {path for path in files if not is_within(path, removed)}
        return sorted(files)

    def _apply_edits(self, edits: list[TextEdit]) -> list[str]:
        """Apply pre-computed text edits to disk with rollback on failure."""
        # Capture the exact original bytes: rollback must restore line endings too.
        originals: dict[str, bytes] = {}
        for edit in edits:
            if edit.file_path not in originals:
                originals[edit.file_path] = Path(edit.file_path).read_bytes()

        changed_files: list[str] = []
        try:
            for edit in edits:
                new_content = apply_text_edits(edit.file_path, [edit])
                write_atomic(edit.file_path, new_content)
                changed_files.append(edit.file_path)
        except Exception:
            # Roll back every already-written file; one failed restore must not skip the rest.
            unrestored: list[str] = []
            for path in dict.fromkeys(changed_files):
                try:
                    write_bytes_atomic(path, originals[path])
                except Exception:
                    unrestored.append(path)
            if unrestored:
                _LOGGER.error("Rollback failed for: %s", ", ".join(unrestored))
            raise
        return changed_files

    def _build_result(self, changes: ChangeSet | None, description: str, apply: bool) -> RefactorResult:
        """Build a model result from rope changes and apply mode."""
        if changes is None:
            return RefactorResult(edits=[], files_affected=[], description=description, applied=False)
        require_free_destinations(changes)  # a preview refuses what applying would
        edits = self._changes_to_edits(changes)
        file_operations = self._changes_to_file_operations(changes)
        files_affected = self._files_after(changes, edits)
        if apply:
            if self._stack_mark is not None:
                self._change_stack_originals.do(self._require_project(), changes)
            elif file_operations:
                # Text-edit writes cannot create, move or remove resources, so rope
                # performs the whole set. ``ChangeSet.do`` undoes every change it
                # completed when a later one fails, so no manual rollback is layered
                # on top (one could delete a resource that existed before this call).
                self._require_project().do(changes)
            else:
                self._apply_edits(edits)
        return RefactorResult(
            edits=edits,
            files_affected=files_affected,
            description=description,
            applied=apply,
            file_operations=file_operations,
        )

    def _find_symbol_offset(self, source_file: str, symbol_name: str) -> int:
        """Find the source offset for a module-level symbol definition by name."""
        content = Path(source_file).read_text(encoding="utf-8")
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            raise RopeError(f"Failed to parse source for symbol lookup: {source_file}: {exc}") from exc

        source_lines = content.splitlines()
        matches: list[tuple[int, int]] = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol_name:
                position = definition_name_position(source_lines, node)
                if position is None:
                    raise RopeError(
                        f"Cannot anchor top-level definition for symbol '{symbol_name}' in {source_file}"
                    )
                matches.append(position)
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == symbol_name:
                        matches.append((target.lineno - 1, target.col_offset))
            if (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == symbol_name
            ):
                matches.append((node.target.lineno - 1, node.target.col_offset))

        if not matches:
            raise RopeError(
                f"Unable to locate one top-level definition for symbol '{symbol_name}' in {source_file}"
            )
        if len(matches) > 1:
            raise RopeError(
                f"Ambiguous top-level definition for symbol '{symbol_name}' in {source_file}"
            )
        line, character = matches[0]
        return self._position_to_offset(source_file, line, character)

    def _workspace_python_file(
        self,
        file_path: str,
        *,
        role: str,
        param: str,
    ) -> tuple[Path, Path]:
        """Resolve one existing Python file and its workspace-relative path.

        ``role`` labels the file in the message; ``param`` names the caller's
        parameter in the ``ToolInputError`` raised for an invalid path. A UNC or
        device-namespace path is refused before ``resolve()``: ``split_module``
        ``target_modules`` keys never pass through the tool boundary's path tables.
        """
        require_local_path(file_path, f"parameter: {param}")
        absolute = Path(file_path).resolve()
        try:
            relative = absolute.relative_to(self._config.workspace_root.resolve())
        except ValueError as exc:
            raise ToolInputError(
                f"{role} is outside the workspace root: {file_path} (parameter: {param})"
            ) from exc
        if absolute.suffix.lower() != ".py" or not absolute.is_file():
            raise ToolInputError(
                f"{role} must be an existing Python file: {file_path} (parameter: {param})"
            )
        return absolute, relative

    async def split_module(
        self,
        source_file: str,
        target_modules: dict[str, list[str]],
        apply: bool,
    ) -> RefactorResult:
        """Move selected globals into two or more modules as one coherent edit.

        Rope's move primitive is sequential: each move must observe all earlier
        moves so imports between newly split modules remain correct. Planning in
        an isolated project provides that evolving state without mutating the
        caller's workspace during preview. The final workspace edits are still
        committed as one stale-source-guarded atomic batch.
        """

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            source, source_relative = self._workspace_python_file(
                source_file,
                role="split_module source_file",
                param="source_file",
            )
            if len(target_modules) < 2:
                raise ToolInputError(
                    "split_module requires at least two target modules (parameter: target_modules)"
                )

            planned_targets: list[tuple[Path, tuple[str, ...]]] = []
            seen_targets: set[Path] = set()
            seen_symbols: set[str] = set()
            for target_file, symbols in target_modules.items():
                target, target_relative = self._workspace_python_file(
                    target_file,
                    role="split_module target module",
                    param="target_modules",
                )
                if target == source:
                    raise ToolInputError(
                        f"split_module target module must differ from source_file: {target_file} "
                        "(parameter: target_modules)"
                    )
                if target_relative in seen_targets:
                    raise ToolInputError(
                        f"Duplicate split_module target module: {target_file} "
                        "(parameter: target_modules)"
                    )
                if not symbols:
                    raise ToolInputError(
                        f"split_module target has no symbols: {target_file} "
                        "(parameter: target_modules)"
                    )

                normalized_symbols: list[str] = []
                for symbol in symbols:
                    validate_identifier(symbol, "target_modules")
                    if symbol in seen_symbols:
                        raise ToolInputError(
                            f"Duplicate split_module symbol: {symbol} (parameter: target_modules)"
                        )
                    seen_symbols.add(symbol)
                    normalized_symbols.append(symbol)

                seen_targets.add(target_relative)
                planned_targets.append((target_relative, tuple(normalized_symbols)))

            snapshots: dict[Path, bytes] = {}
            workspace_root = self._config.workspace_root.resolve()
            for path in python_files(workspace_root).require_complete(RopeError):
                resolved = path.resolve()
                try:
                    relative = resolved.relative_to(workspace_root)
                    snapshots[relative] = resolved.read_bytes()
                except (OSError, ValueError) as exc:
                    raise RopeError(f"Cannot snapshot Python workspace file: {resolved}: {exc}") from exc

            required = {source_relative, *(target for target, _symbols in planned_targets)}
            missing = sorted(str(path) for path in required - snapshots.keys())
            if missing:
                raise RopeError(
                    "split_module files are excluded from workspace Python discovery: "
                    + ", ".join(missing)
                )

            # Cleanup of an unreadable tree must not replace the failure that reports it.
            with TemporaryDirectory(prefix="python-refactor-split-", ignore_cleanup_errors=True) as temp_dir:
                temp_root = Path(temp_dir)
                for relative, content in snapshots.items():
                    temp_path = temp_root / relative
                    temp_path.parent.mkdir(parents=True, exist_ok=True)
                    temp_path.write_bytes(content)

                temp_project = WorkspaceProject(str(temp_root),**cast(Any, self._config.rope_prefs))
                try:
                    for target_relative, planned_symbols in planned_targets:
                        destination_resource = temp_project.get_resource(
                            target_relative.as_posix()
                        )
                        for symbol in planned_symbols:
                            temp_source = temp_root / source_relative
                            source_resource = temp_project.get_resource(
                                source_relative.as_posix()
                            )
                            offset = self._find_symbol_offset(str(temp_source), symbol)
                            changes = create_move(
                                temp_project,
                                source_resource,
                                offset,
                            ).get_changes(cast(Any, destination_resource))
                            temp_project.do(changes)
                finally:
                    temp_project.close()

                for relative, expected in snapshots.items():
                    original_path = workspace_root / relative
                    try:
                        current = original_path.read_bytes()
                    except OSError as exc:
                        raise RopeError(
                            f"Cannot verify split_module source snapshot: {original_path}: {exc}"
                        ) from exc
                    if current != expected:
                        raise RopeError(
                            f"Stale split_module source changed during planning: {original_path}"
                        )

                unexpected_python = sorted(
                    path.relative_to(temp_root)
                    for path in python_files(temp_root, exclude_dirs=set()).require_complete(RopeError)
                    if path.relative_to(temp_root) not in snapshots
                )
                if unexpected_python:
                    raise RopeError(
                        "split_module unexpectedly created Python files: "
                        + ", ".join(str(path) for path in unexpected_python)
                    )

                edits: list[TextEdit] = []
                expected_contents: dict[str, bytes] = {}
                for relative, original_bytes in snapshots.items():
                    generated_bytes = (temp_root / relative).read_bytes()
                    if generated_bytes == original_bytes:
                        continue
                    try:
                        original_text = (
                            original_bytes.decode("utf-8")
                            .replace("\r\n", "\n")
                            .replace("\r", "\n")
                        )
                        generated_text = (
                            generated_bytes.decode("utf-8")
                            .replace("\r\n", "\n")
                            .replace("\r", "\n")
                        )
                    except UnicodeError as exc:
                        raise RopeError(
                            f"split_module produced non-UTF-8 content for {relative}: {exc}"
                        ) from exc
                    original_file_path = str((workspace_root / relative).resolve())
                    edits.append(
                        TextEdit(
                            file_path=original_file_path,
                            range=Range(
                                start=Position(line=0, character=0),
                                end=_end_position_for_content(original_text),
                            ),
                            new_text=generated_text,
                        )
                    )
                    expected_contents[original_file_path] = original_bytes

            files_affected = sorted(edit.file_path for edit in edits)
            if apply and edits:
                apply_text_edits_atomically(edits, expected_contents=expected_contents)
            return RefactorResult(
                edits=edits,
                files_affected=files_affected,
                description=f"Split module into {len(planned_targets)} target modules",
                applied=apply and bool(edits),
            )

        return await self._dispatch(_work, "rope.split_module")

    async def rename(
        self,
        file_path: str,
        line: int,
        character: int,
        new_name: str,
        apply: bool,
    ) -> RefactorResult:
        """Rename a symbol using rope and optionally apply resulting edits."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            changes = WorkspaceRename(project, resource, offset).get_changes(new_name)
            return self._build_result(changes, f"Renamed symbol to '{new_name}'", apply)

        result = await self._dispatch(_work, "rope.rename")
        _LOGGER.debug("rope rename produced %d edits", len(result.edits))
        return result

    async def extract_method(
        self,
        file_path: str,
        start_line: int,
        start_character: int,
        end_line: int,
        end_character: int,
        method_name: str,
        similar: bool = False,
        apply: bool = False,
    ) -> RefactorResult:
        """Extract selected code into a new method and optionally apply edits."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            start = self._position_to_offset(file_path, start_line, start_character, prefix="start_")
            end = self._position_to_offset(file_path, end_line, end_character, prefix="end_")
            changes = ExtractMethod(project, resource, start, end).get_changes(method_name, similar=similar)
            return self._build_result(changes, f"Extracted method '{method_name}'", apply)

        return await self._dispatch(_work, "rope.extract_method")

    async def extract_variable(
        self,
        file_path: str,
        start_line: int,
        start_character: int,
        end_line: int,
        end_character: int,
        variable_name: str,
        apply: bool,
    ) -> RefactorResult:
        """Extract selected expression into a variable and optionally apply edits."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            start = self._position_to_offset(file_path, start_line, start_character, prefix="start_")
            end = self._position_to_offset(file_path, end_line, end_character, prefix="end_")
            changes = ExtractVariable(project, resource, start, end).get_changes(variable_name)
            return self._build_result(changes, f"Extracted variable '{variable_name}'", apply)

        return await self._dispatch(_work, "rope.extract_variable")

    async def inline(self, file_path: str, line: int, character: int, apply: bool) -> RefactorResult:
        """Inline a symbol and optionally apply edits."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            changes = _inline_changes(project, resource, offset, "inline_variable")
            return self._build_result(changes, "Inlined symbol", apply)

        return await self._dispatch(_work, "rope.inline")

    async def move(
        self,
        source_file: str,
        symbol_name: str,
        destination_file: str,
        apply: bool,
    ) -> RefactorResult:
        """Move a symbol to a destination module and optionally apply edits."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            source_resource = self._resource_for_path(source_file, param="source_file")
            destination_resource = self._resource_for_path(destination_file, param="destination_file")
            offset = self._find_symbol_offset(source_file, symbol_name)
            mover = create_move(project, source_resource, offset)
            changes = mover.get_changes(cast(Any, destination_resource))
            return self._build_result(
                changes,
                f"Moved symbol '{symbol_name}' to {destination_file}",
                apply,
            )

        return await self._dispatch(_work, "rope.move")

    async def introduce_parameter(
        self,
        file_path: str,
        line: int,
        character: int,
        parameter_name: str,
        default_value: str,
        apply: bool,
    ) -> RefactorResult:
        """Introduce a parameter and optionally apply resulting edits."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            changes = _introduce_parameter_changes(
                project, resource, offset, parameter_name.strip(), default_value.strip()
            )
            return self._build_result(
                changes,
                f"Introduced parameter '{parameter_name}'",
                apply,
            )

        return await self._dispatch(_work, "rope.introduce_parameter")

    async def encapsulate_field(
        self,
        file_path: str,
        line: int,
        character: int,
        apply: bool,
    ) -> RefactorResult:
        """Encapsulate a field and optionally apply resulting edits."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            changes = EncapsulateField(project, resource, offset).get_changes()
            return self._build_result(changes, "Encapsulated field", apply)

        return await self._dispatch(_work, "rope.encapsulate_field")

    async def change_signature(
        self,
        file_path: str,
        line: int,
        character: int,
        operations: list[SignatureOperation],
        apply: bool,
        correct_edits: Callable[[list[TextEdit]], list[TextEdit]],
    ) -> RefactorResult:
        """Apply ordered signature changes to a function and call sites.

        ``correct_edits`` receives rope's planned edits and returns the edits to report
        and, with ``apply``, write. It runs inside the same operation as the planning and
        the write, so no other write can land between them. Nothing is written when the
        caller timed out or was cancelled before the write began; a begun write finishes.

        .. note::

            Rope's ``ArgumentNormalizer`` / ``ArgumentAdder`` re-emit the
            parameter list without Python 3 type annotations and can drop
            default values (affects ``normalize`` / ``rename`` / ``reorder`` /
            ``add`` / ``remove``). The tool layer passes a LibCST post-pass as
            ``correct_edits`` that restores both while respecting explicit add/rename defaults and
            ``inline_default`` removal.

        ``rename`` renames in place (position, default and call arguments are
        kept) and renames the parameter's body bindings; it raises
        :class:`ToolInputError`, writing nothing, when it cannot prove the
        result equivalent. ``async def`` targets are refused for every operation.

        ``inline_default`` inlines the default at call sites that omit the
        argument and removes it from the definition. Each ``inline_default`` is
        checked against the signature the earlier operations leave: its
        ``index`` must be in range, the target must have a default and no
        earlier parameter may keep one. Violations raise
        :class:`ToolInputError` naming ``index``.
        """

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)

            changers_by_operation = _build_operation_changers(operations)
            try:
                signature = ChangeSignature(project, resource, offset)
            except RopeRefactoringError as exc:
                # The constructor's only RefactoringError: the position is not a def function.
                raise ToolInputError(
                    "change_signature target must be a def function: the position resolves to a lambda, "
                    "a class without __init__, a variable, a module or nothing (parameter: line)"
                ) from exc
            pyname: Any = signature.pyname  # the constructor raised unless this resolved to a function
            pyfunction: Any = pyname.get_object()
            if isinstance(pyfunction.get_ast(), ast.AsyncFunctionDef):
                raise ToolInputError(
                    "change_signature does not support async functions: rope does not rewrite their "
                    "definitions consistently (parameter: line)"
                )
            if pyfunction.get_ast().args.vararg is not None:
                raise ToolInputError(
                    "change_signature does not support functions with *args: rope cannot rewrite "
                    "their header (it emits an unparseable `*args=<default>` and shifts the "
                    "defaults before it) (parameter: line)"
                )
            if (separator_error := _separator_parameters_error(pyfunction.get_ast(), "change_signature")) is not None:
                raise separator_error
            renames = _simulate_signature_operations(
                DefinitionInfo.read(pyfunction), pyfunction.get_ast(), operations, changers_by_operation,
            )
            try:
                changes = signature.get_changes([c for group in changers_by_operation for c in group])
            except AssertionError as exc:
                names = {signature.name, *([signature.others[0]] if signature.others else [])}
                if (diagnosis := _double_star_call_error(project, names)) is None:
                    raise
                raise diagnosis from exc
            _require_single_definition(changes, pyfunction)
            if renames:
                _rename_parameter_bodies(changes, pyfunction, renames)
            planned = self._build_result(changes, "Changed function signature", apply=False)
            edits = correct_edits(planned.edits)
            applied = apply and bool(edits) and not caller_abandoned()
            if applied:
                self._apply_edits(edits)
            return planned.model_copy(update={
                "edits": edits,
                "files_affected": sorted({edit.file_path for edit in edits}),
                "applied": applied,
            })

        return await self._dispatch(_work, "rope.change_signature")

    async def restructure(
        self,
        pattern: str,
        goal: str,
        checks: dict[str, str] | None,
        imports: list[str] | None,
        file_path: str | None,
        apply: bool,
    ) -> RefactorResult:
        """Apply rope restructure pattern replacement and return resulting edits."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resources: list[Resource] | None = None
            if file_path is not None:
                resources = [self._resource_for_path(file_path)]
            refactor = Restructure(project, pattern, goal)
            changes = refactor.get_changes(checks=checks, imports=imports, resources=resources)
            return self._build_result(changes, "Applied structural replacement", apply)

        return await self._dispatch(_work, "rope.restructure")

    async def use_function(
        self,
        file_path: str,
        line: int,
        character: int,
        apply: bool,
    ) -> RefactorResult:
        """Replace duplicated code segments with calls to selected function."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            changes = UseFunction(project, resource, offset).get_changes()
            return self._build_result(changes, "Replaced duplicated code with function call", apply)

        return await self._dispatch(_work, "rope.use_function")

    async def introduce_factory(
        self,
        file_path: str,
        line: int,
        character: int,
        factory_name: str | None,
        global_factory: bool,
        apply: bool,
    ) -> RefactorResult:
        """Introduce a factory helper for selected class constructor."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            refactor = IntroduceFactory(project, resource, offset)
            default_name = f"create_{refactor.get_name().lower()}"
            changes = refactor.get_changes(factory_name or default_name, global_factory=global_factory)
            return self._build_result(changes, "Introduced factory", apply)

        return await self._dispatch(_work, "rope.introduce_factory")

    async def module_to_package(self, file_path: str, apply: bool) -> RefactorResult:
        """Convert a module into a package preserving public imports."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            changes = ModuleToPackage(project, resource).get_changes()
            return self._build_result(changes, "Converted module to package", apply)

        return await self._dispatch(_work, "rope.module_to_package")

    async def local_to_field(
        self,
        file_path: str,
        line: int,
        character: int,
        apply: bool,
    ) -> RefactorResult:
        """Promote local variable usage to instance field."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            changes = LocalToField(project, resource, offset).get_changes()
            return self._build_result(changes, "Promoted local to field", apply)

        return await self._dispatch(_work, "rope.local_to_field")

    async def method_object(
        self,
        file_path: str,
        line: int,
        character: int,
        classname: str | None,
        apply: bool,
    ) -> RefactorResult:
        """Extract selected method logic to a new method-object class."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            changes = MethodObject(project, resource, offset).get_changes(classname=classname)
            return self._build_result(changes, "Extracted method object", apply)

        return await self._dispatch(_work, "rope.method_object")

    async def inline_method(
        self,
        file_path: str,
        line: int,
        character: int,
        apply: bool,
    ) -> RefactorResult:
        """Inline a synchronous function or method body into all call sites and remove the definition."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            changes = _inline_changes(project, resource, offset, "inline_method")
            return self._build_result(changes, "Inlined method", apply)

        return await self._dispatch(_work, "rope.inline_method")

    async def inline_parameter(
        self,
        file_path: str,
        line: int,
        character: int,
        apply: bool,
    ) -> RefactorResult:
        """Copy the default expression to supported call sites that omit the argument.

        Restore function headers to keep the parameter, its default and any calls
        inside headers. Leave parameter references in the body intact.
        """

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            changes = _inline_changes(project, resource, offset, "inline_parameter")
            return self._build_result(changes, "Inlined parameter", apply)

        return await self._dispatch(_work, "rope.inline_parameter")

    async def move_method(
        self,
        file_path: str,
        line: int,
        character: int,
        destination_attr: str,
        apply: bool,
    ) -> RefactorResult:
        """Move a method from one class to another via a destination attribute name."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            mover = create_move(project, resource, offset)
            changes = mover.get_changes(cast(Any, destination_attr))
            return self._build_result(changes, f"Moved method to '{destination_attr}'", apply)

        return await self._dispatch(_work, "rope.move_method")

    async def move_module(
        self,
        source_path: str,
        destination_package: str,
        apply: bool,
    ) -> RefactorResult:
        """Move/rename a module or package, updating all imports project-wide."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            source_resource = self._resource_for_path(source_path, param="source_path")
            dest_resource = self._resource_for_path(destination_package, param="destination_package")
            mover = create_move(project, source_resource, None)
            changes = mover.get_changes(cast(Any, dest_resource))
            return self._build_result(
                changes,
                f"Moved module '{source_path}' to '{destination_package}'",
                apply,
            )

        return await self._dispatch(_work, "rope.move_module")

    async def generate_code(
        self,
        file_path: str,
        line: int,
        character: int,
        kind: str,
        apply: bool,
    ) -> RefactorResult:
        """Generate a missing class, function, variable, module, or package from a usage site."""
        if kind not in _GENERATE_KINDS:
            raise ToolInputError(
                f"Unsupported generation kind: {kind!r}; expected one of "
                f"{', '.join(_GENERATE_KINDS)} (parameter: kind)"
            )

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            offset = self._position_to_offset(file_path, line, character)
            # rope's factory builds the matching _Generate subclass from the usage site;
            # module/package kinds carry resource-creation changes beside the import edit.
            generator = rope_generate.create_generate(kind, project, resource, offset)
            changes = generator.get_changes()
            return self._build_result(changes, f"Generated {kind}", apply)

        return await self._dispatch(_work, "rope.generate_code")

    async def fix_module_names(self, apply: bool) -> RefactorResult:
        """Batch-rename modules to conform to PEP 8 lowercase naming."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            fixer = WorkspaceFixModuleNames(project)
            changes = fixer.get_changes()
            if apply:
                fixer.tree.verify()
            return self._build_result(changes, "Fixed module names to PEP 8 convention", apply)

        return await self._dispatch(_work, "rope.fix_module_names")

    # ── Import organizer methods ──────────────────────────────────────────

    async def expand_star_imports(self, file_path: str, apply: bool) -> RefactorResult:
        """Replace ``from x import *`` with explicit named imports."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            organizer = ImportOrganizer(project)
            changes = organizer.expand_star_imports(resource)
            return self._build_result(changes, "Expanded star imports", apply)

        return await self._dispatch(_work, "rope.expand_star_imports")

    async def relatives_to_absolutes(self, file_path: str, apply: bool) -> RefactorResult:
        """Convert all relative imports to absolute imports."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            organizer = ImportOrganizer(project)
            changes = organizer.relatives_to_absolutes(resource)
            return self._build_result(changes, "Converted relative imports to absolute", apply)

        return await self._dispatch(_work, "rope.relatives_to_absolutes")

    async def froms_to_imports(self, file_path: str, apply: bool) -> RefactorResult:
        """Convert ``from module import name`` to ``import module`` style."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            organizer = ImportOrganizer(project)
            changes = organizer.froms_to_imports(resource)
            return self._build_result(changes, "Converted from-imports to import statements", apply)

        return await self._dispatch(_work, "rope.froms_to_imports")

    async def handle_long_imports(self, file_path: str, apply: bool) -> RefactorResult:
        """Break long import lines per project preferences."""

        def _work() -> RefactorResult:
            project = self._require_project()
            project.validate(project.root)
            resource = self._resource_for_path(file_path)
            organizer = ImportOrganizer(project)
            changes = organizer.handle_long_imports(resource)
            return self._build_result(changes, "Handled long imports", apply)

        return await self._dispatch(_work, "rope.handle_long_imports")

    # ── AutoImport cache ──────────────────────────────────────────────────

    async def autoimport_search(self, name: str) -> list[tuple[str, str]]:
        """Search for importable names using rope's AutoImport SQLite cache.

        Returns ``(import statement, imported name)`` tuples from Rope.
        """

        def _work() -> list[tuple[str, str]]:
            project = self._require_project()
            if self._autoimport is None:
                self._autoimport = _build_autoimport(project)
            results: list[tuple[str, str]] = self._autoimport.search(name)
            return results

        return await self._dispatch(_work, "rope.autoimport_search")

    async def find_errors(self, file_path: str) -> list[dict[str, object]]:
        """Run rope's static analysis for bad name/attribute accesses."""

        def _work() -> list[dict[str, object]]:
            project = self._require_project()
            resource = self._resource_for_path(file_path)
            errors = _rope_find_errors(project, resource)
            results: list[dict[str, object]] = []
            for err in errors:
                lineno = getattr(err, "lineno", None)
                error_msg = getattr(err, "error", str(err))
                results.append({
                    "file_path": str(Path(file_path).resolve()),
                    "line": (lineno - 1) if isinstance(lineno, int) else 0,
                    "message": str(error_msg),
                })
            return results

        return await self._dispatch(_work, "rope.find_errors")

    # ── Undo/Redo History ──

    async def undo(self, count: int = 1) -> RefactorResult:
        """Undo the last *count* refactoring operations."""

        def _work() -> RefactorResult:
            history = self._require_project().history
            available = len(history.undo_list) - (self._stack_mark or 0)
            if count > available:
                # Checked before the loop so no partial undo happens; rope's own
                # HistoryError would otherwise surface as a redacted backend failure.
                if self._stack_mark is not None:
                    raise ToolInputError(
                        f"undo_refactoring: a change stack is active and holds {available} operation(s), "
                        f"fewer than count={count}; commit or roll back the stack to undo earlier ones"
                    )
                raise ToolInputError(
                    f"undo_refactoring: nothing to undo for count={count}; "
                    f"the undo history holds {available} operation(s)"
                )
            _require_unchanged(
                history.undo_list[-count:], "undo_refactoring", "reverted", "Restore those paths first.",
            )
            for _ in range(count):
                history.undo()
            return RefactorResult(
                edits=[], files_affected=[], description=f"Undid {count} operation(s)", applied=True,
            )

        return await self._dispatch(_work, "rope.undo")

    async def redo(self, count: int = 1) -> RefactorResult:
        """Redo the last *count* undone refactoring operations."""

        def _work() -> RefactorResult:
            history = self._require_project().history
            available = len(history.redo_list)
            if count > available:
                raise ToolInputError(
                    f"redo_refactoring: nothing to redo for count={count}; "
                    f"the redo history holds {available} operation(s)"
                )
            redone = history.redo_list[-count:][::-1]  # in the order rope runs them
            require_free_destinations(*redone)
            _require_unchanged(
                _inverse_changes(redone), "redo_refactoring", "redone", "Restore those paths first.",
            )
            for _ in range(count):
                history.redo()
            return RefactorResult(
                edits=[], files_affected=[], description=f"Redid {count} operation(s)", applied=True,
            )

        return await self._dispatch(_work, "rope.redo")

    async def get_history(self) -> list[HistoryEntry]:
        """Return the refactoring history as a list of HistoryEntry objects."""

        def _work() -> list[HistoryEntry]:
            history = self._require_project().history
            entries: list[HistoryEntry] = []
            for change_set in getattr(history, "undo_list", []):
                description = str(getattr(change_set, "description", change_set))
                date = str(getattr(change_set, "date", ""))
                resources = getattr(change_set, "resources", [])
                file_paths = [str(r.path) for r in resources if hasattr(r, "path")]
                entries.append(HistoryEntry(
                    description=description,
                    date=date,
                    files_affected=file_paths,
                ))
            return entries

        return await self._dispatch(_work, "rope.get_history")

    # ── Change Stack ──

    def _hold_history(self) -> int:
        """Stop rope trimming history (it keeps 32 entries) and return the limit to restore."""
        prefs = self._require_project().prefs
        limit = int(prefs.get("max_history_items"))
        prefs.set("max_history_items", sys.maxsize)
        return limit

    def _end_stack(self) -> None:
        """Forget the open change stack and restore the history limit."""
        self._require_project().prefs.set("max_history_items", self._stack_history_limit)
        self._stack_mark = None
        self._change_stack_originals = RecordedBytes()

    async def begin_change_stack(self) -> str:
        """Start a new atomic change stack for chaining refactorings."""

        def _work() -> str:
            if self._stack_mark is not None:
                raise ToolInputError(
                    "begin_change_stack: a change stack is already active; "
                    "call commit_change_stack or rollback_change_stack first"
                )
            self._stack_mark = len(self._require_project().history.undo_list)
            self._stack_history_limit = self._hold_history()
            self._change_stack_originals = RecordedBytes()
            return "Change stack started"

        return await self._dispatch(_work, "rope.begin_change_stack")

    async def commit_change_stack(self) -> RefactorResult:
        """Fold the stack's history entries into one and keep its edits. Writes no file."""

        def _work() -> RefactorResult:
            mark = self._stack_mark
            if mark is None:
                raise ToolInputError(
                    "commit_change_stack: no active change stack to commit; call begin_change_stack first"
                )
            history = self._require_project().history
            merged = ChangeSet("merged changes", timestamp=time.time())
            for leaf in (leaf for entry in history.undo_list[mark:] for leaf in basic_changes(entry)):
                merged.add_change(leaf)
            edits = self._changes_to_edits(merged)
            result = RefactorResult(
                edits=edits,
                files_affected=self._files_after(merged, edits),
                description="Change stack committed",
                applied=True,
                file_operations=self._changes_to_file_operations(merged),
            )
            history.undo_list[mark:] = [merged] if merged.changes else []
            self._end_stack()
            return result

        return await self._dispatch(_work, "rope.commit_change_stack")

    async def rollback_change_stack(self) -> str:
        """Revert every change recorded since ``begin_change_stack``."""

        def _work() -> str:
            mark = self._stack_mark
            if mark is None:
                raise ToolInputError(
                    "rollback_change_stack: no active change stack to roll back; call begin_change_stack first"
                )
            history = self._require_project().history
            # A refusal leaves the stack open; commit_change_stack always remains possible.
            _require_unchanged(
                history.undo_list[mark:],
                "rollback_change_stack",
                "reverted",
                "Restore those paths, or call commit_change_stack to keep the current files.",
            )
            try:
                rewind(self._require_project(), mark, self._change_stack_originals)
                # An undo made inside the stack would otherwise redo rolled-back work.
                del history.redo_list[:]
            finally:
                self._end_stack()
            return "Change stack rolled back"

        return await self._dispatch(_work, "rope.rollback_change_stack")

    # ── Atomic multi-step transaction ──

    @staticmethod
    def validate_transaction_steps(steps: list[tuple[str, dict[str, Any]]]) -> None:
        """Pre-flight validation for a transaction's whole step list.

        Pure (no project I/O): rejects an empty list, any step naming a tool
        outside :data:`TRANSACTION_TOOLS`, and any step missing a string
        ``file_path``. ALL steps are checked up front so an unknown tool in a
        later step is caught before the first step is pushed. Raises
        :class:`ToolInputError` — these are caller-correctable *input* errors,
        not execution failures, so they surface as ``[INVALID_INPUT]`` with
        nothing applied.
        """
        if not steps:
            raise ToolInputError("refactor_transaction 'steps' requires at least one step")
        for index, (tool, args) in enumerate(steps):
            if tool not in TRANSACTION_TOOLS:
                raise ToolInputError(
                    f"transaction step {index} tool '{tool}' is not supported. "
                    f"Supported tools: {', '.join(TRANSACTION_TOOLS)}"
                )
            if not isinstance(args.get("file_path"), str):
                raise ToolInputError(
                    f"transaction step {index} ('{tool}') requires a string 'file_path' argument"
                )

    def _build_step_changes(self, tool: str, args: dict[str, Any]) -> ChangeSet:
        """Build the rope ``ChangeSet`` for one transaction step against running source.

        Re-reads the rope project for every call so each step previews against
        the *current* (partially-edited) tree — the resolved running-source
        model. Raises :class:`ToolInputError` for a path outside the workspace root or a
        position outside the file, and :class:`RopeError` for an unsupported tool or a
        non-string ``file_path``.
        """
        project = self._require_project()
        project.validate(project.root)

        file_path = args.get("file_path")
        if not isinstance(file_path, str):
            raise RopeError(f"transaction step '{tool}' requires a string 'file_path' argument")
        resource = self._resource_for_path(file_path)

        if tool == "rename_symbol":
            offset = self._position_to_offset(file_path, int(args["line"]), int(args["character"]))
            return WorkspaceRename(project, resource, offset).get_changes(str(args["new_name"]))
        if tool == "extract_method":
            start = self._position_to_offset(
                file_path, int(args["start_line"]), int(args["start_character"]), prefix="start_",
            )
            end = self._position_to_offset(
                file_path, int(args["end_line"]), int(args["end_character"]), prefix="end_",
            )
            return ExtractMethod(project, resource, start, end).get_changes(
                str(args["method_name"]), similar=bool(args.get("similar", False)),
            )
        if tool == "extract_variable":
            start = self._position_to_offset(
                file_path, int(args["start_line"]), int(args["start_character"]), prefix="start_",
            )
            end = self._position_to_offset(
                file_path, int(args["end_line"]), int(args["end_character"]), prefix="end_",
            )
            extractor = ExtractVariable(project, resource, start, end)
            return extractor.get_changes(str(args["variable_name"]))
        if tool in ("inline_variable", "inline_method"):
            offset = self._position_to_offset(file_path, int(args["line"]), int(args["character"]))
            return _inline_changes(project, resource, offset, "refactor_transaction")

        raise RopeError(
            f"transaction tool '{tool}' is not supported. Supported tools: {', '.join(TRANSACTION_TOOLS)}"
        )

    def _changed_char_spans(self, changes: ChangeSet) -> dict[str, set[tuple[int, int]]]:
        """Return, per absolute file path, the set of ``(line, col)`` cells a step changes.

        Computed by diffing each ``ChangeContents`` against current disk content
        (running-source coordinate space) at *character* granularity, so two
        independent edits on the same physical line do not falsely collide —
        only edits that touch the same span do. Lines whose length changes are
        marked from the first differing column to end-of-line on both sides.
        """
        spans: dict[str, set[tuple[int, int]]] = {}
        for change in changes.changes:
            if not isinstance(change, ChangeContents):
                continue
            absolute_file = _absolute_path(str(self._config.workspace_root / change.resource.path))
            old_lines = Path(absolute_file).read_text(encoding="utf-8").splitlines()
            new_lines = str(change.new_contents).splitlines()
            cells: set[tuple[int, int]] = set()
            line_matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
            for line_op, old_start, old_end, new_start, new_end in line_matcher.get_opcodes():
                if line_op == "equal":
                    continue

                old_block = old_lines[old_start:old_end]
                new_block = new_lines[new_start:new_end]
                paired_count = min(len(old_block), len(new_block))
                for offset in range(paired_count):
                    old = old_block[offset]
                    new = new_block[offset]
                    char_matcher = SequenceMatcher(None, old, new, autojunk=False)
                    for char_op, i1, i2, j1, j2 in char_matcher.get_opcodes():
                        if char_op == "equal":
                            continue
                        for col in range(i1, max(i2, i1 + 1)):
                            cells.add((old_start + offset, col))
                        for col in range(j1, max(j2, j1 + 1)):
                            cells.add((new_start + offset, col))

                for offset, old in enumerate(old_block[paired_count:], start=paired_count):
                    for col in range(max(len(old), 1)):
                        cells.add((old_start + offset, col))
                for offset, new in enumerate(new_block[paired_count:], start=paired_count):
                    for col in range(max(len(new), 1)):
                        cells.add((new_start + offset, col))
            if cells:
                spans[absolute_file] = cells
        return spans

    async def apply_transaction(self, steps: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
        """Execute an ordered ``(tool, args)`` sequence atomically under one change stack.

        Pre-flight validation (empty list / unknown tool / missing ``file_path``)
        is the caller's responsibility via :meth:`validate_transaction_steps` and
        is NOT repeated here — by the time execution begins the step list is
        assumed well-formed. Each step previews against the running
        (partially-edited) source, is checked for overlap against character spans
        already touched in this transaction, then applied through rope history so
        the next step sees the mutation.

        On an *execution* failure — a step's refactoring raises mid-sequence, or
        an overlap is detected — history is rewound to where the transaction began
        and a structured failure outcome is RETURNED (not raised), so the caller
        can report per-step status. Disk is left byte-identical to the
        pre-transaction state on abort.

        Returns a dict with keys:
        ``committed`` (bool), ``step_meta`` (list of per-applied-step dicts with
        ``tool``/``files_affected``/``edit_count``), ``failed_index`` (int index
        of the aborting step, or ``None`` on success) and ``error`` (the failure
        cause string, or ``None`` on success).
        """
        def _run(mark: int) -> dict[str, Any]:
            project = self._require_project()
            touched: dict[str, set[tuple[int, int]]] = {}
            step_meta: list[dict[str, Any]] = []
            originals = RecordedBytes()
            for index, (tool, args) in enumerate(steps):
                try:
                    changes = self._build_step_changes(tool, args)
                    step_spans = self._changed_char_spans(changes)

                    # Overlap guard: a step may not touch a character span already
                    # modified by an earlier step in this transaction.
                    for file_path, cells in step_spans.items():
                        prior = touched.get(file_path)
                        if prior is not None and prior & cells:
                            raise RopeError(
                                f"transaction step '{tool}' overlaps a prior step's edits in {file_path}; "
                                "aborting and rolling back."
                            )

                    originals.do(project, changes)
                except Exception as exc:
                    # Execution failure: revert every change already pushed in
                    # this transaction and report which step aborted and why.
                    rewind(project, mark, originals)
                    cause: Exception = exc
                    if isinstance(exc, MismatchedTokenError):
                        cause = _non_nfkc_identifier_error(tool, project) or exc
                    return {
                        "committed": False,
                        "step_meta": step_meta,
                        "failed_index": index,
                        "error": str(cause) or cause.__class__.__name__,
                    }

                files_affected = sorted(step_spans)
                for file_path, cells in step_spans.items():
                    touched.setdefault(file_path, set()).update(cells)
                step_meta.append({
                    "tool": tool,
                    "files_affected": files_affected,
                    "edit_count": len([c for c in changes.changes if isinstance(c, ChangeContents)]),
                })
            return {"committed": True, "step_meta": step_meta, "failed_index": None, "error": None}

        def _work() -> dict[str, Any]:
            project = self._require_project()
            mark = len(project.history.undo_list)
            limit = self._hold_history()
            try:
                return _run(mark)
            finally:
                project.prefs.set("max_history_items", limit)

        return await self._dispatch(_work, "rope.apply_transaction")

    # ── Multi-Project Refactoring ──

    async def multi_project_rename(
        self,
        additional_roots: list[str],
        file_path: str,
        line: int,
        character: int,
        new_name: str,
        apply: bool = False,
    ) -> RefactorResult:
        """Rename a symbol across multiple Rope projects simultaneously."""
        from rope.refactor.multiproject import MultiProjectRefactoring  # type: ignore[import-untyped]  # noqa: PLC0415

        def _work() -> RefactorResult:
            project = self._require_project()
            other_projects = [WorkspaceProject(root, **cast(Any, self._config.rope_prefs)) for root in additional_roots]
            try:
                resource = self._resource_for_path(file_path)
                offset = self._position_to_offset(file_path, line, character)
                # Rope's proxy adds the primary project supplied at call time;
                # passing it here as well duplicates its ChangeSet and can make
                # a later-project failure restore the wrong primary contents.
                multi = MultiProjectRefactoring(WorkspaceRename, other_projects)
                renamer = multi(project, resource, offset)
                project_changes = renamer.get_all_changes(new_name)
                all_edits: list[TextEdit] = []
                all_files: list[str] = []
                for proj, changes in project_changes:
                    for change in changes.changes:
                        if isinstance(change, ChangeContents):
                            file_path_str = str(Path(proj.root.real_path) / change.resource.path)
                            all_files.append(file_path_str)
                            all_edits.append(TextEdit(
                                file_path=file_path_str,
                                range=Range(
                                    start=Position(line=0, character=0),
                                    end=_end_position_for_content(change.resource.read()),
                                ),
                                new_text=change.new_contents,
                            ))
                # Rope computes every project's final ChangeSet before this point. Apply
                # them as one composite history entry so a failure in any project rolls
                # back earlier writes and one undo reverses the whole cross-project rename.
                combined = ChangeSet(f"Multi-project rename to '{new_name}'")
                for _, changes in project_changes:
                    for change in changes.changes:
                        combined.add_change(change)
                require_free_destinations(combined)  # a preview refuses what applying would
                if apply:
                    project.do(combined)
                return RefactorResult(
                    edits=all_edits,
                    files_affected=sorted(set(all_files)),
                    description=f"Multi-project rename to '{new_name}'",
                    applied=apply,
                )
            except MismatchedTokenError as exc:
                diagnosis = _non_nfkc_identifier_error("multi_project_rename", project, *other_projects)
                if diagnosis is None:
                    raise
                raise diagnosis from exc
            finally:
                for proj in other_projects:
                    proj.close()

        return await self._dispatch(_work, "rope.multi_project_rename")
