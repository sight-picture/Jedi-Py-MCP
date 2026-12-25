"""Every caller that addresses a definition by name lands on the name token."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from python_refactor_mcp.backends.rope_backend import RopeBackend
from python_refactor_mcp.models import CallHierarchyItem, Position, Range
from python_refactor_mcp.tools.analysis.references import _snap_to_symbol  # pyright: ignore[reportPrivateUsage]
from python_refactor_mcp.tools.metrics.test_map import get_test_coverage_map
from python_refactor_mcp.tools.navigation.hierarchy import (
    _resolve_class_position,  # pyright: ignore[reportPrivateUsage]
    call_hierarchy,
)
from python_refactor_mcp.tools.search._helpers import scan_module_level_symbols
from python_refactor_mcp.tools.search.constructors import _class_definition_sites  # pyright: ignore[reportPrivateUsage]
from python_refactor_mcp.util.scan import parse_python_file
from tests.helpers import make_config

Site = Callable[[Path, str], Awaitable[tuple[int, int]]]


async def _coverage_map(path: Path, _name: str) -> tuple[int, int]:
    pyright = AsyncMock()
    pyright.workspace_root = path.parent
    pyright.get_references.return_value = []
    await get_test_coverage_map(pyright, file_path=str(path))
    _, line, character, _ = pyright.get_references.await_args.args
    return line, character


async def _snap(path: Path, _name: str) -> tuple[int, int]:
    position = _snap_to_symbol(str(path), 0, 0)
    assert position is not None
    return position


async def _class_position(path: Path, name: str) -> tuple[int, int]:
    position = _resolve_class_position(str(path), 0, 0, name)
    assert position is not None
    return position


async def _call_hierarchy_retry(path: Path, root_path: Path | None) -> tuple[int, int]:
    """Return the position of the retry that follows an empty or external first root."""
    pyright = AsyncMock()
    empty_range = Range(start=Position(line=0, character=0), end=Position(line=0, character=0))
    roots = (
        []
        if root_path is None
        else [CallHierarchyItem(name="x", kind="function", file_path=str(root_path), range=empty_range)]
    )
    pyright.prepare_call_hierarchy.side_effect = [roots, []]
    pyright.get_incoming_calls.return_value = []
    await call_hierarchy(pyright, str(path), 0, 0, direction="callers")
    _, line, character = pyright.prepare_call_hierarchy.await_args_list[1].args
    return line, character


async def _unresolved_retry(path: Path, _name: str) -> tuple[int, int]:
    return await _call_hierarchy_retry(path, None)


async def _decorator_retry(path: Path, _name: str) -> tuple[int, int]:
    return await _call_hierarchy_retry(path, path.parent / "external.py")


async def _module_symbols(path: Path, _name: str) -> tuple[int, int]:
    start = scan_module_level_symbols(path).symbols[0].range.start
    return start.line, start.character


async def _constructor_sites(path: Path, name: str) -> tuple[int, int]:
    parsed, _ = parse_python_file(path)
    assert parsed is not None
    _, line, character = _class_definition_sites(name, [parsed])[0]
    return line, character


async def _rope_offset(path: Path, name: str) -> tuple[int, int]:
    backend = RopeBackend(make_config(path.parent))
    backend.initialize()
    try:
        offset = backend._find_symbol_offset(str(path), name)  # pyright: ignore[reportPrivateUsage]
    finally:
        backend.close()
    before = path.read_text(encoding="utf-8")[:offset]
    return before.count("\n"), offset - before.rfind("\n") - 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("site", "source", "name", "expected"),
    [
        (_coverage_map, "def f(): pass\n", "f", (0, 4)),
        (_coverage_map, "def \\\n    f(): pass\n", "f", (1, 4)),
        (_snap, "async def a(): pass\n", "a", (0, 10)),
        (_class_position, "class s: pass\n", "s", (0, 6)),
        (_unresolved_retry, "def f(): pass\n", "f", (0, 4)),
        (_decorator_retry, "@staticmethod\ndef f(): pass\n", "f", (1, 4)),
        (_module_symbols, "async def a(): pass\n", "a", (0, 10)),
        (_constructor_sites, "class s: pass\n", "s", (0, 6)),
        (_rope_offset, "def f(): pass\n", "f", (0, 4)),
    ],
)
async def test_each_caller_anchors_on_the_name_token(
    tmp_path: Path, site: Site, source: str, name: str, expected: tuple[int, int]
) -> None:
    path = tmp_path / "module.py"
    path.write_text(source, encoding="utf-8")

    assert await site(path, name) == expected
