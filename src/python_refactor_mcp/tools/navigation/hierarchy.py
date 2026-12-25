"""Call hierarchy and type hierarchy navigation tools."""

from __future__ import annotations

import ast
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypeVar

from python_refactor_mcp.errors import ToolInputError
from python_refactor_mcp.models import (
    CallHierarchyItem,
    CallHierarchyResult,
    TypeHierarchyItem,
    TypeHierarchyResult,
)
from python_refactor_mcp.util.def_headers import definition_name_position

from ._protocols import PyrightNavigationBackend

_VALID_DIRECTIONS = {"callers", "callees", "both"}
_LOGGER = logging.getLogger(__name__)
_VALID_TYPE_DIRECTIONS = {"supertypes", "subtypes", "both"}

_T = TypeVar("_T", CallHierarchyItem, TypeHierarchyItem)

_KeyTuple = tuple[str, int, int, str]


def _hierarchy_item_key(item: CallHierarchyItem | TypeHierarchyItem) -> _KeyTuple:
    """Build a stable key for hierarchy item deduplication."""
    return (item.file_path, item.range.start.line, item.range.start.character, item.name)


async def _traverse_hierarchy(
    root: _T,
    depth: int,
    fetch_next: Callable[[_T], Awaitable[list[_T]]],
    max_items: int | None,
) -> tuple[list[_T], bool]:
    """Traverse a hierarchy breadth-first up to the requested depth.

    Works for both call hierarchy and type hierarchy items.
    """
    visited: set[_KeyTuple] = {_hierarchy_item_key(root)}
    discovered: dict[_KeyTuple, _T] = {}
    pending: deque[tuple[_T, int]] = deque([(root, 0)])

    while pending:
        current, current_depth = pending.popleft()
        if current_depth >= depth:
            continue

        next_items = await fetch_next(current)
        for next_item in next_items:
            key = _hierarchy_item_key(next_item)
            if key in visited:
                continue
            visited.add(key)
            discovered[key] = next_item
            if max_items is not None and len(discovered) >= max_items:
                return sorted(discovered.values(), key=_hierarchy_item_key), True
            pending.append((next_item, current_depth + 1))

    return sorted(discovered.values(), key=_hierarchy_item_key), False


def _resolve_class_position(
    file_path: str,
    line: int,
    character: int,
    class_name: str | None,
) -> tuple[int, int] | None:
    """Find the exact class-name token position via AST when Pyright needs precise cursor placement."""
    try:
        source = Path(file_path).read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, SyntaxError):
        return None

    source_lines = source.splitlines()

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        # Match by class_name if provided, otherwise by proximity to the requested line.
        if class_name is not None:
            if node.name != class_name:
                continue
        elif abs((node.lineno - 1) - line) > 2:
            continue

        return definition_name_position(source_lines, node) or (node.lineno - 1, node.col_offset)

    return None


def enclosing_class_name(file_path: str, line: int) -> str | None:
    """Return the innermost class containing a 0-based source line."""
    try:
        tree = ast.parse(Path(file_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, SyntaxError):
        return None

    matches = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        and node.lineno - 1 <= line <= (node.end_lineno or node.lineno) - 1
    ]
    if not matches:
        return None
    return max(matches, key=lambda node: node.lineno).name


async def call_hierarchy(
    pyright: PyrightNavigationBackend,
    file_path: str,
    line: int,
    character: int,
    direction: str = "both",
    depth: int = 1,
    max_items: int | None = 200,
) -> CallHierarchyResult:
    """Get incoming and outgoing call hierarchy data."""
    if direction not in _VALID_DIRECTIONS:
        valid = ", ".join(sorted(_VALID_DIRECTIONS))
        raise ToolInputError(f"direction is invalid: '{direction}'. Expected one of: {valid}")
    if depth < 1:
        raise ToolInputError("depth must be greater than or equal to 1")

    roots = await pyright.prepare_call_hierarchy(file_path, line, character)

    # Decorator detection: if the resolved root points outside the workspace
    # (e.g., stdlib contextlib.py or site-packages), the cursor likely landed on
    # a decorator.  Retry targeting the `def` keyword of the actual function.
    if roots:
        root_file = roots[0].file_path
        try:
            resolved_root = Path(root_file).resolve()
            is_external = "site-packages" in str(resolved_root) or resolved_root != Path(file_path).resolve()
            if is_external and str(resolved_root) != str(Path(file_path).resolve()):
                # Find the actual def line via AST
                source = Path(file_path).read_text(encoding="utf-8")
                tree = ast.parse(source)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        # Match by line proximity: decorator_list precedes the def
                        node_line = node.lineno - 1
                        decorator_lines = [d.lineno - 1 for d in node.decorator_list] if node.decorator_list else []
                        if line == node_line or line in decorator_lines:
                            # Retry on the function name.
                            retry_line, retry_col = definition_name_position(source.splitlines(), node) or (
                                node_line,
                                node.col_offset,
                            )
                            new_roots = await pyright.prepare_call_hierarchy(file_path, retry_line, retry_col)
                            if new_roots:
                                roots = new_roots
                            break
        except (OSError, SyntaxError):
            # AST retry is optional enrichment; retain the original backend roots.
            _LOGGER.debug("class call-hierarchy retry failed for %s", file_path, exc_info=True)

    # If no roots found or the root has an empty name (common for class methods),
    # try locating the method/function name via AST and retrying.
    if not roots or (roots and not roots[0].name):
        try:
            source = Path(file_path).read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                node_line = node.lineno - 1
                node_end = (node.end_lineno - 1) if node.end_lineno else node_line
                # Match if the requested line falls within the function range.
                if not (node_line <= line <= node_end):
                    continue
                # Retry with the exact function name position.
                name_line, name_col = definition_name_position(source.splitlines(), node) or (
                    node_line,
                    node.col_offset,
                )
                retry_roots = await pyright.prepare_call_hierarchy(file_path, name_line, name_col)
                if retry_roots and retry_roots[0].name:
                    roots = retry_roots
                    break
        except (OSError, SyntaxError):
            # AST retry is optional enrichment; retain the original backend roots.
            _LOGGER.debug("call-hierarchy symbol retry failed for %s", file_path, exc_info=True)

    if not roots:
        placeholder = CallHierarchyItem.model_validate(
            {
                "name": "",
                "kind": "function",
                "file_path": file_path,
                "range": {
                    "start": {"line": line, "character": character},
                    "end": {"line": line, "character": character},
                },
            }
        )
        return CallHierarchyResult(item=placeholder, callers=[], callees=[], truncated=False)

    root = roots[0]
    callers: list[CallHierarchyItem] = []
    callees: list[CallHierarchyItem] = []
    truncated = False

    if direction in {"callers", "both"}:
        callers, callers_truncated = await _traverse_hierarchy(root, depth, pyright.get_incoming_calls, max_items)
        truncated = truncated or callers_truncated

    if direction in {"callees", "both"}:
        callees, callees_truncated = await _traverse_hierarchy(root, depth, pyright.get_outgoing_calls, max_items)
        truncated = truncated or callees_truncated

    return CallHierarchyResult(item=root, callers=callers, callees=callees, truncated=truncated)


async def type_hierarchy(
    pyright: PyrightNavigationBackend,
    file_path: str,
    line: int,
    character: int,
    direction: str = "both",
    depth: int = 3,
    max_items: int | None = 200,
    class_name: str | None = None,
) -> TypeHierarchyResult:
    """Get incoming and outgoing type hierarchy data."""
    if direction not in _VALID_TYPE_DIRECTIONS:
        valid = ", ".join(sorted(_VALID_TYPE_DIRECTIONS))
        raise ToolInputError(f"direction is invalid: '{direction}'. Expected one of: {valid}")
    if depth < 1:
        raise ToolInputError("depth must be greater than or equal to 1")

    # LspFeatureUnsupportedError (LSP_UNSUPPORTED) propagates deliberately: a
    # Pyright that does not implement type hierarchy must surface as an error,
    # not as the empty placeholder below.
    roots = await pyright.prepare_type_hierarchy(file_path, line, character)

    # Retry with AST-resolved class name position when a supported Pyright
    # returns empty (cursor may be on the `class` keyword instead of the name token).
    if not roots:
        resolved = _resolve_class_position(file_path, line, character, class_name)
        if resolved and (resolved[0] != line or resolved[1] != character):
            roots = await pyright.prepare_type_hierarchy(file_path, resolved[0], resolved[1])

    if not roots:
        # Try to determine the class name from AST for a useful placeholder.
        fallback_name = class_name or ""
        if not fallback_name:
            try:
                source = Path(file_path).read_text(encoding="utf-8")
                tree = ast.parse(source)
                for node in ast.walk(tree):
                    if isinstance(node, ast.ClassDef) and abs((node.lineno - 1) - line) <= 2:
                        fallback_name = node.name
                        break
            except (OSError, SyntaxError):
                # The placeholder remains valid without optional AST class naming.
                _LOGGER.debug("type-hierarchy placeholder derivation failed for %s", file_path, exc_info=True)
        placeholder = TypeHierarchyItem.model_validate(
            {
                "name": fallback_name,
                "kind": "class",
                "file_path": file_path,
                "range": {
                    "start": {"line": line, "character": character},
                    "end": {"line": line, "character": character},
                },
            }
        )
        return TypeHierarchyResult(item=placeholder, supertypes=[], subtypes=[], truncated=False)

    root = roots[0]
    supertypes: list[TypeHierarchyItem] = []
    subtypes: list[TypeHierarchyItem] = []
    truncated = False

    if direction in {"supertypes", "both"}:
        supertypes, super_truncated = await _traverse_hierarchy(root, depth, pyright.get_supertypes, max_items)
        truncated = truncated or super_truncated

    if direction in {"subtypes", "both"}:
        subtypes, sub_truncated = await _traverse_hierarchy(root, depth, pyright.get_subtypes, max_items)
        truncated = truncated or sub_truncated

    return TypeHierarchyResult(item=root, supertypes=supertypes, subtypes=subtypes, truncated=truncated)
