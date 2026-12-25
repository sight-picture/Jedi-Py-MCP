"""Unit tests for the test_impact_select analysis tool."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, call, patch

import pytest

from python_refactor_mcp.models import CallHierarchyItem, Position, Range, SymbolAnchor
from python_refactor_mcp.tools import analysis


def _item(name: str, path: str, line: int) -> CallHierarchyItem:
    return CallHierarchyItem(
        name=name,
        kind="function",
        file_path=path,
        range=Range(
            start=Position(line=line, character=0),
            end=Position(line=line, character=1),
        ),
    )


def _pyright(root: Path = Path("/repo")) -> AsyncMock:
    pyright = AsyncMock()
    pyright.workspace_root = root
    return pyright


@pytest.mark.asyncio
async def test_test_impact_select_classifies_callers_by_workspace_relative_test_paths(tmp_path: Path) -> None:
    """latest.py is not a test; a tests/ module is; an ancestor tests/ dir of the workspace is ignored."""
    workspace = tmp_path / "tests" / "proj"
    source = str(workspace / "mod.py")
    roots = [_item("target", source, 1), _item("other_target", source, 3)]
    callers = [
        _item("uses_latest", str(workspace / "latest.py"), 1),
        _item("uses_src", str(workspace / "src" / "user.py"), 1),
        _item("helper_caller", str(workspace / "tests" / "helpers.py"), 1),
    ]
    pyright = _pyright(workspace)
    pyright.prepare_call_hierarchy.side_effect = [[root] for root in roots]
    pyright.get_incoming_calls.side_effect = lambda item: callers if item in roots else []
    anchors = [SymbolAnchor(file_path=source, line=line, character=0) for line in (1, 3)]

    with patch.object(type(tmp_path), "resolve", autospec=True, side_effect=type(tmp_path).resolve) as resolve:
        result = await analysis.test_impact_select(pyright, anchors)
        root_resolves = resolve.call_args_list.count(call(workspace))

    expected_file = str(workspace / "tests" / "helpers.py")
    expected_id = f"{expected_file}::helper_caller"
    assert [(entry.symbol, entry.affected_test_files, entry.pytest_node_ids) for entry in result.entries] == [
        ("target", [expected_file], [expected_id]),
        ("other_target", [expected_file], [expected_id]),
    ]
    assert result.total_affected_tests == 1
    assert root_resolves == 1


@pytest.mark.asyncio
async def test_test_impact_select_returns_test_node_ids() -> None:
    """Test-file callers become pytest node IDs; the symbol name is the root."""
    root = _item("target", "/repo/mod.py", 1)
    test_caller = _item("test_target", "/repo/tests/test_mod.py", 5)
    prod_caller = _item("other", "/repo/mod2.py", 9)

    pyright = _pyright()
    pyright.prepare_call_hierarchy.return_value = [root]

    async def _incoming(item: CallHierarchyItem) -> list[CallHierarchyItem]:
        if item.name == "target":
            return [test_caller, prod_caller]
        return []

    pyright.get_incoming_calls.side_effect = _incoming

    result = await analysis.test_impact_select(
        pyright, [SymbolAnchor(file_path="/repo/mod.py", line=1, character=0)]
    )

    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry.symbol == "target"
    assert entry.pytest_node_ids == ["/repo/tests/test_mod.py::test_target"]
    assert entry.affected_test_files == ["/repo/tests/test_mod.py"]
    assert result.total_affected_tests == 1


@pytest.mark.asyncio
async def test_test_impact_select_excludes_non_test_callers() -> None:
    """Callers outside test files are dropped from the result."""
    root = _item("target", "/repo/mod.py", 1)
    prod_caller = _item("other", "/repo/mod2.py", 9)

    pyright = _pyright()
    pyright.prepare_call_hierarchy.return_value = [root]

    async def _incoming(item: CallHierarchyItem) -> list[CallHierarchyItem]:
        if item.name == "target":
            return [prod_caller]
        return []

    pyright.get_incoming_calls.side_effect = _incoming

    result = await analysis.test_impact_select(
        pyright, [SymbolAnchor(file_path="/repo/mod.py", line=1, character=0)]
    )

    assert result.entries[0].pytest_node_ids == []
    assert result.entries[0].affected_test_files == []
    assert result.total_affected_tests == 0


@pytest.mark.asyncio
async def test_test_impact_select_handles_no_callers() -> None:
    """A symbol with no callers yields a valid empty entry, not an error."""
    root = _item("target", "/repo/mod.py", 1)

    pyright = _pyright()
    pyright.prepare_call_hierarchy.return_value = [root]
    pyright.get_incoming_calls.return_value = []

    result = await analysis.test_impact_select(
        pyright, [SymbolAnchor(file_path="/repo/mod.py", line=1, character=0)]
    )

    assert result.entries[0].symbol == "target"
    assert result.entries[0].pytest_node_ids == []
    assert result.total_affected_tests == 0
    assert result.truncated is False


@pytest.mark.asyncio
async def test_class_method_node_id_is_exactly_collectable(tmp_path: Path) -> None:
    """Class callers include the class segment and collect to one pytest test."""
    test_file = tmp_path / "test_sample.py"
    test_file.write_text(
        "class TestFeature:\n"
        "    def test_target(self):\n"
        "        assert True\n",
        encoding="utf-8",
    )
    root = _item("target", str(tmp_path / "mod.py"), 1)
    test_caller = _item("test_target", str(test_file), 1)
    pyright = _pyright(tmp_path)
    pyright.prepare_call_hierarchy.return_value = [root]
    pyright.get_incoming_calls.side_effect = lambda item: [test_caller] if item.name == "target" else []

    result = await analysis.test_impact_select(
        pyright, [SymbolAnchor(file_path=str(tmp_path / "mod.py"), line=1, character=0)]
    )

    node_id = result.entries[0].pytest_node_ids[0]
    assert node_id == f"{test_file}::TestFeature::test_target"
    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", node_id],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert collected.returncode == 0, collected.stderr
    assert collected.stdout.count("::TestFeature::test_target") == 1
