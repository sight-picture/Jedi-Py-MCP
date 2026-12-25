"""Detect dead code candidates using diagnostics and reference counts."""

from __future__ import annotations

import ast
import asyncio
import re
from collections.abc import Iterator
from pathlib import Path

from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.errors import BackendError, ToolInputError
from python_refactor_mcp.models import (
    DeadCodeItem,
    Diagnostic,
    PaginatedDeadCode,
    Range,
    ScanFailure,
)
from python_refactor_mcp.util.scan import parse_python_file

from ._helpers import (
    DIAGNOSTIC_TAG_UNNECESSARY,
    PyrightSearchBackend,
    iter_module_level_symbols,
    resolve_target_files,
    score_dead_code_confidence,
)

_SCAN_CONCURRENCY = 10

_UNACCESSED_HINT = re.compile(r'"([^"]+)" is not accessed')
# Calls that can read a local by name, which Pyright does not count as an access.
_NAMESPACE_READERS = frozenset({"locals", "vars", "eval", "exec"})
_NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _is_dead_code_diagnostic(diagnostic: Diagnostic) -> bool:
    """Return True if the diagnostic indicates unused/dead code."""
    lowered = diagnostic.message.lower()
    has_unnecessary_tag = DIAGNOSTIC_TAG_UNNECESSARY in diagnostic.tags
    return has_unnecessary_tag or "unused" in lowered or "not accessed" in lowered


def _dead_item_from_diagnostic(diagnostic: Diagnostic) -> DeadCodeItem:
    """Convert a dead-code diagnostic into a DeadCodeItem."""
    lowered = diagnostic.message.lower()
    quoted = re.findall(r"['\"]([^'\"]+)['\"]", diagnostic.message)
    name = quoted[0] if quoted else "unknown"
    reason = "unused diagnostic"
    return DeadCodeItem(
        name=name,
        kind="import" if "import" in lowered else "symbol",
        file_path=diagnostic.file_path,
        range=diagnostic.range,
        reason=reason,
        confidence=score_dead_code_confidence(name, reason),
    )


def _own_scope_nodes(function: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """Yield the nodes of a function body without entering nested functions, classes or lambdas."""
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        if isinstance(node, _NESTED_SCOPES):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


def _removable_locals(tree: ast.Module) -> set[tuple[int, str]]:
    """Return ``(line, name)`` of the function-local bindings that can be deleted when unused.

    An allow-list: assignment, annotated assignment, walrus, ``with ... as name`` and
    ``except ... as name``. Loop, unpacking, comprehension and ``match`` targets are
    syntactically required; parameters, ``_`` names, ``global``/``nonlocal`` names and
    every local of a function that reads its namespace by name are never reported.
    """
    removable: set[tuple[int, str]] = set()
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        arguments = function.args
        kept = {
            argument.arg
            for argument in (
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
                arguments.vararg,
                arguments.kwarg,
            )
            if argument is not None
        }
        bindings: list[tuple[int, str]] = []
        reads_namespace = False
        for node in _own_scope_nodes(function):
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
                targets = [node.target]
            elif isinstance(node, ast.withitem) and node.optional_vars is not None:
                targets = [node.optional_vars]
            elif isinstance(node, ast.ExceptHandler) and node.name is not None:
                bindings.append((node.lineno - 1, node.name))
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                kept.update(node.names)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                reads_namespace = reads_namespace or node.func.id in _NAMESPACE_READERS
            bindings.extend(
                (target.lineno - 1, target.id) for target in targets if isinstance(target, ast.Name)
            )
        if not reads_namespace:
            removable.update(
                (line, name) for line, name in bindings if name not in kept and not name.startswith("_")
            )
    return removable


def _unused_local_items(diagnostics: list[Diagnostic]) -> list[DeadCodeItem]:
    """Convert the unused hints of one file into items for its removable local variables."""
    candidates = [
        (diagnostic, match[1])
        for diagnostic in diagnostics
        if diagnostic.severity == "hint" and (match := _UNACCESSED_HINT.fullmatch(diagnostic.message))
    ]
    if not candidates:
        return []
    # A file that does not parse is already a symbol_scan failure; report no guesses for it.
    parsed, _failure = parse_python_file(candidates[0][0].file_path)
    if parsed is None:
        return []
    removable = _removable_locals(parsed.tree)
    reason = "unused diagnostic"
    return [
        DeadCodeItem(
            name=name,
            kind="variable",
            file_path=diagnostic.file_path,
            range=diagnostic.range,
            reason=reason,
            confidence=score_dead_code_confidence(name, reason),
        )
        for diagnostic, name in candidates
        if (diagnostic.range.start.line, name) in removable
    ]


async def _check_symbol(
    pyright: PyrightSearchBackend,
    sem: asyncio.Semaphore,
    path: Path,
    name: str,
    kind: str,
    symbol_range: Range,
) -> DeadCodeItem | None:
    """Return a dead-code item when the symbol has no references anywhere."""
    # include_declaration=False: every returned location is a use, so ONE reference
    # (same file or not) keeps the symbol alive. The threshold below depends on this
    # flag; change them together. A location at the declaration itself is skipped in
    # case the backend still echoes it.
    async with sem:
        references = await pyright.get_references(
            str(path),
            symbol_range.start.line,
            symbol_range.start.character,
            False,
        )
    resolved_path = str(path.resolve())
    for ref in references:
        ref_path = getattr(ref, "file_path", None)
        if not isinstance(ref_path, str):
            continue
        ref_start = ref.range.start
        is_declaration = (
            ref_path == resolved_path
            and ref_start.line == symbol_range.start.line
            and ref_start.character == symbol_range.start.character
        )
        if not is_declaration:
            return None
    reason = "no references"
    return DeadCodeItem(
        name=name,
        kind=kind,
        file_path=resolved_path,
        range=symbol_range,
        reason=reason,
        confidence=score_dead_code_confidence(name, reason),
    )


async def dead_code_detection(
    pyright: PyrightSearchBackend,
    config: ServerConfig,
    file_path: str | None = None,
    exclude_patterns: list[str] | None = None,
    directory: str | None = None,
    exclude_test_files: bool = True,
    file_paths: list[str] | None = None,
    offset: int = 0,
    limit: int | None = None,
) -> PaginatedDeadCode:
    """Detect dead code candidates using diagnostics and reference counts."""
    resolved = resolve_target_files(file_path, file_paths, directory, config, exclude_test_files)
    target_files = resolved.files
    target_paths = {str(path.resolve()) for path in target_files}

    dead_items: dict[tuple[str, str, int, int], DeadCodeItem] = {}
    compiled_excludes = [re.compile(pattern) for pattern in (exclude_patterns or [])]

    # Phase 1: Collect diagnostics for all target files in one batch (one resync of the
    # open documents, bounded concurrency). A per-file failure is a scan failure;
    # cancellation propagates.
    diag_results = await pyright.get_diagnostics_with_hints_many(
        [str(path) for path in target_files], concurrency=_SCAN_CONCURRENCY
    )
    rule_items: list[DeadCodeItem] = []
    hint_items: list[DeadCodeItem] = []
    scan_failures: list[ScanFailure] = list(resolved.failures)
    for path, diag_result in zip(target_files, diag_results, strict=True):
        if isinstance(diag_result, list):
            own = [d for d in diag_result if d.file_path in target_paths]
            rule_items.extend(
                _dead_item_from_diagnostic(d) for d in own if d.severity != "hint" and _is_dead_code_diagnostic(d)
            )
            hint_items.extend(_unused_local_items(own))
        else:
            scan_failures.append(
                ScanFailure(
                    file_path=str(path.resolve()),
                    phase="diagnostics",
                    error_type=type(diag_result).__name__,
                )
            )

    # Rule diagnostics come last so they win over the hint for the same binding.
    for item in (*hint_items, *rule_items):
        if any(pattern.search(item.name) for pattern in compiled_excludes):
            continue
        key = (item.file_path, item.name, item.range.start.line, item.range.start.character)
        dead_items[key] = item

    # Phase 2: Collect symbols and check references with bounded concurrency.
    sem = asyncio.Semaphore(_SCAN_CONCURRENCY)
    symbols_to_check: list[tuple[Path, str, str, Range]] = []
    for path in target_files:
        try:
            symbols = iter_module_level_symbols(path, skip_decorated=True)
        except (OSError, SyntaxError, UnicodeError) as exc:
            scan_failures.append(
                ScanFailure(
                    file_path=str(path.resolve()),
                    phase="symbol_scan",
                    error_type=type(exc).__name__,
                )
            )
            continue
        for name, kind, symbol_range in symbols:
            if name == "__all__":
                continue
            if any(pattern.search(name) for pattern in compiled_excludes):
                continue
            symbols_to_check.append((path, name, kind, symbol_range))

    ref_results = await asyncio.gather(
        *[_check_symbol(pyright, sem, p, n, k, r) for p, n, k, r in symbols_to_check],
        return_exceptions=True,
    )
    for (path, name, _kind, _symbol_range), ref_result in zip(
        symbols_to_check, ref_results, strict=True
    ):
        if isinstance(ref_result, DeadCodeItem):
            key = (ref_result.file_path, ref_result.name, ref_result.range.start.line, ref_result.range.start.character)
            dead_items[key] = ref_result
        elif isinstance(ref_result, (BackendError, ToolInputError)):
            scan_failures.append(
                ScanFailure(
                    file_path=str(path.resolve()),
                    phase="references",
                    error_type=type(ref_result).__name__,
                    subject=name,
                )
            )
        elif isinstance(ref_result, BaseException):
            raise ref_result

    # Phase 3: Sort and paginate results.
    all_items = sorted(
        dead_items.values(),
        key=lambda item: (item.file_path, item.name, item.range.start.line, item.range.start.character),
    )
    total_count = len(all_items)
    items = all_items[offset:] if offset > 0 else all_items
    truncated = False
    if limit is not None and limit > 0 and len(items) > limit:
        items = items[:limit]
        truncated = True
    return PaginatedDeadCode(
        items=items,
        total_count=total_count,
        offset=offset,
        truncated=truncated,
        scan_failures=scan_failures,
    )
