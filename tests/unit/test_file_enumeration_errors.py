"""Filesystem scan failures must be visible at each workspace scan boundary."""

from __future__ import annotations

import errno
import os
import re
import stat
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Never
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from python_refactor_mcp import tool_registry
from python_refactor_mcp.backends.rope_backend import RopeBackend
from python_refactor_mcp.errors import BackendError, RopeError, ToolInputError
from python_refactor_mcp.models import PaginatedDeadCode, ScanFailure
from python_refactor_mcp.tool_runtime import MultiWorkspaceContext, tool_error_boundary
from python_refactor_mcp.tools import analysis, metrics, navigation, refactoring, search
from python_refactor_mcp.workspace_registry import WorkspaceBackends, WorkspaceRegistry
from tests.helpers import make_config, make_diag, make_location, many_returning

type DeniedWalk = tuple[set[Path], Callable[..., None]]

_PRIVATE_PAYLOAD = "fixture-only enumeration error details"


@dataclass(frozen=True)
class WorkspaceScan:
    root: Path
    source: Path
    denied: Path

    @property
    def failure(self) -> ScanFailure:
        return ScanFailure(file_path=str(self.denied), phase="enumerate", error_type="PermissionError")


@pytest.fixture
def workspace(tmp_path: Path) -> WorkspaceScan:
    root = tmp_path / "workspace"
    source = root / "lower" / "sample.py"
    source.parent.mkdir(parents=True)
    source.write_text("import upper\n\nclass Widget:\n    pass\n\nx = Widget(1)\n", encoding="utf-8")
    # Search tools still report failures in directories they entered before filtering test files.
    denied = root / "tests"
    denied.mkdir()
    (denied / "hidden.py").write_text("raise AssertionError\n", encoding="utf-8")
    (root / ".venv").mkdir()
    return WorkspaceScan(root, source, denied)


@pytest.fixture
def denied_walk(monkeypatch: pytest.MonkeyPatch) -> DeniedWalk:
    """Inject errors at selected paths while running the real top-down walk."""
    original = os.scandir
    attempted: set[Path] = set()

    def install(*denied: Path, during_iteration: bool = False) -> None:
        def scandir(path: int | str | bytes | os.PathLike[str] | os.PathLike[bytes] | None = None) -> object:
            if path is None or isinstance(path, int):
                return original(path)
            directory = Path(os.fsdecode(path))
            attempted.add(directory)
            if directory not in denied:
                return original(path)
            failure = PermissionError(errno.EACCES, _PRIVATE_PAYLOAD, directory)
            if during_iteration:
                def fail_on_next() -> Never:
                    raise failure

                return nullcontext(iter(fail_on_next, None))
            raise failure

        monkeypatch.setattr(os, "scandir", scandir)

    return attempted, install


def _unavailable_stat(
    monkeypatch: pytest.MonkeyPatch, target: Path, error: OSError
) -> set[Path]:
    """Fail the raising lookup and mirror the legacy Windows predicate result."""
    original_stat = Path.stat
    attempted: set[Path] = set()

    def check_stat(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if path == target:
            attempted.add(path)
            raise error
        return original_stat(path, follow_symlinks=follow_symlinks)

    def predicate(original: Callable[..., bool]) -> Callable[..., bool]:
        def check(path: object) -> bool:
            if isinstance(path, Path) and path == target:
                attempted.add(path)
                return False
            return original(path)

        return check

    monkeypatch.setattr(Path, "stat", check_stat)
    for name in ("exists", "isdir", "isfile"):
        monkeypatch.setattr(os.path, name, predicate(getattr(os.path, name)))
    return attempted


@pytest.mark.parametrize("kind", ["directory", "python_file"])
async def test_entry_metadata_errors_reach_partial_and_strict_scans(
    workspace: WorkspaceScan, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    target = workspace.denied
    # A readable nested workspace must still be scanned.
    (workspace.source.parent / "pyproject.toml").write_text("[project]\nname = 'nested'\n", encoding="utf-8")
    if kind == "directory":
        original_scandir = os.scandir

        def scandir(path: Path | str) -> object:
            if Path(path) != workspace.root:
                return original_scandir(path)
            with original_scandir(path) as entries:
                wrapped = [
                    SimpleNamespace(
                        name=entry.name,
                        is_dir=MagicMock(side_effect=PermissionError(errno.EACCES, _PRIVATE_PAYLOAD)),
                    )
                    if entry.name == target.name else entry
                    for entry in entries
                ]
            return nullcontext(iter(wrapped))

        monkeypatch.setattr(os, "scandir", scandir)
    else:
        target = workspace.denied / "hidden.py"
        _unavailable_stat(monkeypatch, target, PermissionError(errno.EACCES, _PRIVATE_PAYLOAD))

    config = make_config(workspace.root)
    partial = await metrics.get_module_dependencies(config)
    assert partial.modules == [str(workspace.source)]
    assert partial.scan_failures == [
        ScanFailure(file_path=str(target), phase="enumerate", error_type="PermissionError")
    ]

    pyright = AsyncMock()
    with pytest.raises(BackendError, match=r"enumerate.*PermissionError") as raised:
        await navigation.get_symbol_outline(pyright, config)

    assert _PRIVATE_PAYLOAD not in str(raised.value)
    pyright.get_document_symbols.assert_not_awaited()


async def test_entry_metadata_keeps_entries_yielded_before_iterator_failure(
    workspace: WorkspaceScan, monkeypatch: pytest.MonkeyPatch
) -> None:
    direct = workspace.root / "direct.py"
    direct.write_text("pass\n", encoding="utf-8")
    original_scandir = os.scandir

    def scandir(path: Path | str) -> object:
        if Path(path) != workspace.root:
            return original_scandir(path)
        with original_scandir(path) as entries:
            by_name = {entry.name: entry for entry in entries}

        def fail_midstream() -> Iterator[os.DirEntry[str]]:
            yield by_name[direct.name]
            yield by_name[workspace.source.parent.name]
            raise PermissionError(errno.EACCES, _PRIVATE_PAYLOAD)

        return nullcontext(fail_midstream())

    monkeypatch.setattr(os, "scandir", scandir)

    result = await metrics.get_module_dependencies(make_config(workspace.root))

    assert result.modules == [str(path) for path in sorted([direct, workspace.source])]
    assert result.scan_failures == [
        ScanFailure(file_path=str(workspace.root), phase="enumerate", error_type="PermissionError")
    ]


@pytest.mark.parametrize(
    ("change", "failure_type"),
    [("denied", "PermissionError"), ("vanished", "FileNotFoundError"), ("symlink", None)],
)
async def test_entry_metadata_rechecks_queued_directory_before_descending(
    workspace: WorkspaceScan, denied_walk: DeniedWalk, monkeypatch: pytest.MonkeyPatch,
    change: str, failure_type: str | None,
) -> None:
    attempted, track = denied_walk
    track()
    original_lstat = Path.lstat

    def lstat(path: Path) -> os.stat_result:
        if path != workspace.denied:
            return original_lstat(path)
        # Initial classification still sees a real directory. Only descent sees the change.
        if change == "denied":
            raise PermissionError(errno.EACCES, _PRIVATE_PAYLOAD)
        if change == "vanished":
            raise FileNotFoundError(errno.ENOENT, _PRIVATE_PAYLOAD)
        metadata = original_lstat(path)
        return os.stat_result((stat.S_IFLNK, *metadata[1:]))

    monkeypatch.setattr(Path, "lstat", lstat)
    missing = workspace.root / "vanished.py"
    missing.touch()
    _unavailable_stat(monkeypatch, missing, FileNotFoundError(errno.ENOENT, _PRIVATE_PAYLOAD))

    result = await metrics.get_module_dependencies(make_config(workspace.root))

    assert result.modules == [str(workspace.source)]
    assert workspace.denied not in attempted
    assert result.scan_failures == (
        [ScanFailure(file_path=str(workspace.denied), phase="enumerate", error_type=failure_type)]
        if failure_type else []
    )


@pytest.mark.parametrize("scope", ["single", "batch", "directory"])
@pytest.mark.parametrize("state", [
    "denied",
    "missing",
    "wrong_kind",
    pytest.param("invalid_name", marks=pytest.mark.skipif(os.name != "nt", reason="Windows filename syntax")),
])
@pytest.mark.parametrize("tool_name", ["search", "outline"])
async def test_target_metadata_at_search_and_outline_tool_boundaries(
    workspace: WorkspaceScan, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    scope: str, state: str, tool_name: str,
) -> None:
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])
    pyright.get_references.return_value = []
    registered = WorkspaceRegistry()
    await registered.set_roots([workspace.root])
    registry = MagicMock()
    registry.resolve_workspace_root.side_effect = registered.resolve_workspace_root
    registry.get_backends = AsyncMock(return_value=WorkspaceBackends(
        config=make_config(workspace.root), pyright=pyright, jedi=MagicMock(), rope=MagicMock()
    ))
    context = SimpleNamespace(
        request_context=SimpleNamespace(lifespan_context=MultiWorkspaceContext(registry, cli_workspace_root=None))
    )

    target = workspace.denied if scope == "directory" else workspace.denied / "hidden.py"
    error_type = "PermissionError"
    attempted: set[Path] = set()
    if state == "denied":
        attempted = _unavailable_stat(monkeypatch, target, PermissionError(errno.EACCES, _PRIVATE_PAYLOAD))
    elif state == "missing":
        target = workspace.root / "does_not_exist"
        error_type = "FileNotFoundError"
    elif state == "invalid_name":
        target = workspace.root / "bad<name.py"
        error_type = "FileNotFoundError"
    elif scope == "directory":
        target = workspace.source
        error_type = "NotADirectoryError"
    else:
        target = workspace.denied
        error_type = "IsADirectoryError"

    args: dict[str, str | list[str]]
    if scope == "directory":
        args = {"directory": str(target)}
        input_message = f"{target} is not an existing directory (parameter: directory)"
    elif scope == "batch":
        args = {"file_paths": [str(workspace.source), str(target)]}
        input_message = f"file_paths is not an existing file: {target}"
    else:
        args = {"file_path": str(target)}
        input_message = f"file_path is not an existing file: {target}"

    if tool_name == "search":
        search_result = await tool_error_boundary(tool_registry.dead_code_detection)(
            context, **args, exclude_test_files=False
        )
        assert search_result.scan_failures == [
            ScanFailure(file_path=str(target), phase="resolve", error_type=error_type)
        ]
        assert {item.name for item in search_result.items} == ({"Widget", "x"} if scope == "batch" else set())
    else:
        expected = (
            r"^\[BACKEND\].*Failure ID: [a-f0-9]{12}\.$" if state == "denied"
            else re.escape(f"[INVALID_INPUT] {input_message}")
        )
        with pytest.raises(ToolError, match=expected) as raised:
            await tool_error_boundary(tool_registry.get_symbol_outline)(context, **args)
        pyright.get_document_symbols.assert_not_awaited()
        assert _PRIVATE_PAYLOAD not in str(raised.value)
        assert _PRIVATE_PAYLOAD not in caplog.text

    registry.get_backends.assert_awaited_once_with(str(workspace.source if scope == "batch" else target))
    if state == "denied":
        assert attempted == {target}


@pytest.mark.parametrize("during_iteration", [False, True], ids=["open", "iterate"])
async def test_dependency_scan_keeps_readable_siblings_and_reports_denied_directory(
    workspace: WorkspaceScan, denied_walk: DeniedWalk, during_iteration: bool
) -> None:
    attempted, deny = denied_walk
    excluded = workspace.root / ".venv"
    deny(workspace.denied, excluded, during_iteration=during_iteration)

    result = await metrics.get_module_dependencies(make_config(workspace.root))

    assert result.modules == [str(workspace.source)]
    assert [edge.import_name for edge in result.dependencies] == ["upper"]
    assert result.files_scanned == 1
    assert workspace.denied in attempted
    assert excluded not in attempted
    assert result.scan_failures == [workspace.failure]


async def test_diagnostics_distinguishes_a_denied_root_from_an_empty_root(
    tmp_path: Path, denied_walk: DeniedWalk
) -> None:
    denied = tmp_path / "denied"
    denied.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    denied_walk[1](denied)
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = []

    clean = await analysis.get_workspace_diagnostics(pyright, make_config(empty))
    failed = await analysis.get_workspace_diagnostics(pyright, make_config(denied))

    assert clean.items == failed.items == []
    assert clean.total_count == failed.total_count == 0
    assert clean.scan_failures == []
    assert failed.scan_failures == [
        ScanFailure(file_path=str(denied), phase="enumerate", error_type="PermissionError")
    ]


async def test_workspace_diagnostics_keeps_readable_summaries_and_reports_failed_directories(
    workspace: WorkspaceScan, denied_walk: DeniedWalk
) -> None:
    denied_walk[1](workspace.denied)
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([make_diag(str(workspace.source), 1)])

    result = await analysis.get_workspace_diagnostics(pyright, make_config(workspace.root), limit=1)

    assert [item.file_path for item in result.items] == [str(workspace.source)]
    assert result.total_count == 1
    assert not result.truncated
    assert result.scan_failures == [workspace.failure]


async def test_pathless_diagnostics_rejects_incomplete_traversal_at_tool_boundary(
    workspace: WorkspaceScan,
    denied_walk: DeniedWalk,
    caplog: pytest.LogCaptureFixture,
) -> None:
    denied_walk[1](workspace.denied)
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [[make_diag(str(workspace.source), 1)]]
    backends = WorkspaceBackends(
        config=make_config(workspace.root), pyright=pyright, jedi=MagicMock(), rope=MagicMock()
    )
    registry = MagicMock()
    registry.implicit_workspace.return_value = backends
    context = SimpleNamespace(
        request_context=SimpleNamespace(lifespan_context=MultiWorkspaceContext(registry, cli_workspace_root=None))
    )

    tool = tool_error_boundary(tool_registry.get_diagnostics)
    with pytest.raises(ToolError, match=r"^\[PYRIGHT_BACKEND\].*Failure ID: [a-f0-9]{12}\.$") as raised:
        await tool(context)

    pyright.get_diagnostics_with_hints_many.assert_not_awaited()
    assert _PRIVATE_PAYLOAD not in str(raised.value)
    assert _PRIVATE_PAYLOAD not in caplog.text
    assert any(record.getMessage().startswith("Backend failure id=") for record in caplog.records)


@pytest.mark.parametrize("scope", ["single", "batch"])
async def test_explicit_diagnostics_paths_skip_workspace_traversal(
    workspace: WorkspaceScan, denied_walk: DeniedWalk, scope: str
) -> None:
    attempted, deny = denied_walk
    deny(workspace.root)
    pyright = AsyncMock()
    diagnostic = make_diag(str(workspace.source), 1)
    pyright.get_diagnostics_with_hints.return_value = [diagnostic]
    pyright.get_diagnostics_with_hints_many.return_value = [[diagnostic]]

    source = str(workspace.source)
    result = await analysis.get_diagnostics(
        pyright,
        config=make_config(workspace.root),
        file_path=source if scope == "single" else None,
        file_paths=[source] if scope == "batch" else None,
    )

    assert result == [diagnostic]
    assert workspace.root not in attempted


@pytest.mark.parametrize("explicit_directory", [False, True])
async def test_outline_rejects_incomplete_traversal_before_backend_queries(
    workspace: WorkspaceScan, denied_walk: DeniedWalk, explicit_directory: bool
) -> None:
    denied_walk[1](workspace.denied)
    pyright = AsyncMock()
    pyright.get_document_symbols.return_value = []
    directory = str(workspace.root) if explicit_directory else None

    with pytest.raises(BackendError, match="enumerat"):
        await navigation.get_symbol_outline(pyright, make_config(workspace.root), directory=directory)

    pyright.get_document_symbols.assert_not_awaited()


async def test_outline_keeps_input_validation_precedence(
    workspace: WorkspaceScan, denied_walk: DeniedWalk
) -> None:
    denied_walk[1](workspace.denied)
    pyright = AsyncMock()
    pyright.get_document_symbols.return_value = []
    config = make_config(workspace.root)

    with pytest.raises(ToolInputError, match="existing directory"):
        await navigation.get_symbol_outline(pyright, config, directory=str(workspace.source), name_pattern="[")
    with pytest.raises(ToolInputError, match="valid regex"):
        await navigation.get_symbol_outline(pyright, config, name_pattern="[")
    with pytest.raises(ToolInputError, match="limit must be greater"):
        await navigation.get_symbol_outline(pyright, config, limit=0)


async def test_coupling_keeps_metrics_from_readable_modules(
    workspace: WorkspaceScan, denied_walk: DeniedWalk
) -> None:
    (workspace.root / "upper.py").write_text("pass\n", encoding="utf-8")
    denied_walk[1](workspace.denied)

    result = await metrics.get_coupling_metrics(make_config(workspace.root))

    assert result.files_scanned == 2
    assert any(item.module == str(workspace.source) and item.efferent_coupling == 1 for item in result.items)
    assert result.scan_failures == [workspace.failure]


async def test_layer_scan_keeps_violations_from_readable_modules(
    workspace: WorkspaceScan, denied_walk: DeniedWalk
) -> None:
    denied_walk[1](workspace.denied)

    result = await metrics.check_layer_violations(make_config(workspace.root), [["upper"], ["lower"]])

    assert result.files_scanned == 1
    assert [(item.source_module, item.target_module) for item in result.items] == [(str(workspace.source), "upper")]
    assert result.scan_failures == [workspace.failure]


@pytest.mark.parametrize("tool", [search.dead_code_detection, search.unused_symbol_sweep])
async def test_symbol_scans_keep_readable_candidates_and_report_denied_test_named_directories(
    workspace: WorkspaceScan, denied_walk: DeniedWalk, tool: Callable[..., Awaitable[PaginatedDeadCode]]
) -> None:
    denied_walk[1](workspace.denied)
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])
    pyright.get_references.return_value = []

    result = await tool(pyright, make_config(workspace.root), exclude_test_files=True)

    assert "Widget" in {item.name for item in result.items}
    assert result.scan_failures == [workspace.failure]


@pytest.mark.parametrize("class_name", ["Widget", "Absent"])
async def test_constructor_search_reports_denied_directory_even_when_class_is_absent(
    workspace: WorkspaceScan, denied_walk: DeniedWalk, class_name: str
) -> None:
    denied_walk[1](workspace.denied)
    pyright = AsyncMock()
    pyright.get_references.return_value = [make_location(str(workspace.source), line=5, character=4)]

    result = await search.find_constructors(pyright, make_config(workspace.root), class_name)

    assert [item.arguments for item in result.items] == ([["1"]] if class_name == "Widget" else [])
    assert result.files_scanned == 1
    assert result.scan_failures == [workspace.failure]


async def test_structural_search_keeps_matches_and_reports_denied_directory(
    workspace: WorkspaceScan, denied_walk: DeniedWalk
) -> None:
    denied_walk[1](workspace.denied)

    matches, files_scanned, failures = await search.structural_search(
        make_config(workspace.root), "m.Call(func=m.Name('Widget'))"
    )

    assert [(match.file_path, match.matched_text) for match in matches] == [(str(workspace.source), "Widget(1)")]
    assert files_scanned == 1
    assert failures == [workspace.failure]


async def test_circular_import_fix_refuses_to_apply_an_incomplete_dependency_graph(
    workspace: WorkspaceScan, denied_walk: DeniedWalk
) -> None:
    first = workspace.root / "first.py"
    second = workspace.root / "second.py"
    first.write_text(
        "from second import Item\n\ndef identity(value: Item) -> Item:\n    return value\n", encoding="utf-8"
    )
    second.write_text("import first\n\nclass Item:\n    pass\n", encoding="utf-8")
    originals = {path: path.read_bytes() for path in (first, second)}
    denied_walk[1](workspace.denied)
    pyright = AsyncMock()
    pyright.get_diagnostics.return_value = []

    with pytest.raises(BackendError, match="dependency scanning"):
        await refactoring.fix_circular_imports(pyright, make_config(workspace.root), file_path=str(first), apply=True)

    assert {path: path.read_bytes() for path in originals} == originals
    pyright.notify_file_changed.assert_not_awaited()


@pytest.mark.parametrize("apply", [False, True])
async def test_split_module_requires_complete_workspace_snapshots(
    workspace: WorkspaceScan, denied_walk: DeniedWalk, apply: bool
) -> None:
    source = workspace.root / "source.py"
    alpha = workspace.root / "alpha.py"
    beta = workspace.root / "beta.py"
    source.write_text(
        "class Beta:\n    pass\n\nclass Alpha:\n    def make(self):\n        return Beta()\n", encoding="utf-8"
    )
    alpha.touch()
    beta.touch()
    originals = {path: path.read_bytes() for path in (source, alpha, beta, workspace.source)}
    backend = RopeBackend(make_config(workspace.root))
    backend.initialize()
    denied_walk[1](workspace.denied)

    with pytest.raises(RopeError, match="enumerat"):
        await backend.split_module(str(source), {str(alpha): ["Alpha"], str(beta): ["Beta"]}, apply=apply)

    assert {path: path.read_bytes() for path in originals} == originals


@pytest.mark.parametrize("apply", [False, True])
async def test_split_module_rejects_an_unlistable_generated_folder(
    workspace: WorkspaceScan, monkeypatch: pytest.MonkeyPatch, apply: bool
) -> None:
    source = workspace.root / "source.py"
    alpha = workspace.root / "alpha.py"
    beta = workspace.root / "beta.py"
    source.write_text("class Beta:\n    pass\n\nclass Alpha:\n    pass\n", encoding="utf-8")
    alpha.touch()
    beta.touch()
    originals = {path: path.read_bytes() for path in (source, alpha, beta, workspace.source)}
    backend = RopeBackend(make_config(workspace.root))
    backend.initialize()
    scratch = workspace.root.parent / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    original_scandir = os.scandir

    def scandir(path: str | os.PathLike[str] = ".") -> object:
        directory = Path(path)
        if directory.name == workspace.source.parent.name and directory.is_relative_to(scratch):
            raise PermissionError(errno.EACCES, _PRIVATE_PAYLOAD, str(directory))
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)

    with pytest.raises(RopeError, match="Could not enumerate"):
        await backend.split_module(str(source), {str(alpha): ["Alpha"], str(beta): ["Beta"]}, apply=apply)

    assert {path: path.read_bytes() for path in originals} == originals


@pytest.mark.parametrize("revert", ["undo", "rollback_change_stack"])
async def test_revert_refuses_a_created_folder_it_cannot_list(
    workspace: WorkspaceScan, monkeypatch: pytest.MonkeyPatch, revert: str
) -> None:
    """The listing fails only during the safety check; the later removal would succeed."""
    module = workspace.root / "mod.py"
    module.write_text("value = 1\n", encoding="utf-8")
    backend = RopeBackend(make_config(workspace.root))
    backend.initialize()
    if revert == "rollback_change_stack":
        await backend.begin_change_stack()
    await backend.module_to_package(str(module), apply=True)
    package = workspace.root / "mod"
    added = package / "new.py"
    added.write_text("mine = 1\n", encoding="utf-8")
    original_scandir = os.scandir
    denials = [package]

    def scandir(path: str | os.PathLike[str] = ".") -> object:
        if Path(path) in denials:
            denials.remove(Path(path))
            raise PermissionError(errno.EACCES, _PRIVATE_PAYLOAD, str(path))
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)

    with pytest.raises(RopeError):
        await getattr(backend, revert)()

    assert (package / "__init__.py").read_text(encoding="utf-8") == "value = 1\n"
    assert added.read_text(encoding="utf-8") == "mine = 1\n"
    assert not module.exists()
