"""What rope may do to the tree: no overwrite, no nesting, no version-control program (ADR 0023)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import platformdirs
import pytest

from python_refactor_mcp.backends.rope_backend import RopeBackend
from python_refactor_mcp.backends.rope_project import WorkspaceRename
from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.errors import RopeError, ToolInputError

_TAKEN = "destination is already taken"


def _backend(root: Path, **rope_prefs: object) -> RopeBackend:
    config = ServerConfig(
        workspace_root=root,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs=dict(rope_prefs),
    )
    backend = RopeBackend(config)
    backend.initialize()
    return backend


def _write(root: Path, files: dict[str, bytes]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every file and folder below *root* by its on-disk name, cache folders apart."""
    found: dict[str, bytes | None] = {}
    for current, folders, files in os.walk(root):
        folders[:] = [name for name in folders if name not in {"__pycache__", ".git"}]
        for name in folders + files:
            path = Path(current) / name
            found[path.relative_to(root).as_posix()] = path.read_bytes() if path.is_file() else None
    return found


_Operation = Callable[[RopeBackend, Path, bool], Awaitable[object]]


def _rename_imported(new_name: str) -> _Operation:
    """Rename the module that ``use.py`` imports on its first line."""

    async def run(backend: RopeBackend, root: Path, apply: bool) -> object:
        return await backend.rename(str(root / "use.py"), 0, 7, new_name, apply=apply)

    return run


def _move(source: str, destination: str) -> _Operation:
    async def run(backend: RopeBackend, root: Path, apply: bool) -> object:
        return await backend.move_module(str(root / source), str(root / destination), apply=apply)

    return run


async def _to_package(backend: RopeBackend, root: Path, apply: bool) -> object:
    return await backend.module_to_package(str(root / "a.py"), apply=apply)


_USE = b"import a\r\nvalue = 1\n"
_MODULE = {"a.py": b"A = 1\n", "use.py": _USE}
_PACKAGE = {"a/__init__.py": b"", "a/m.py": b"A = 1\n", "use.py": _USE}
_HOLDER = {"p/__init__.py": b""}


@pytest.mark.asyncio
@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
@pytest.mark.parametrize(
    ("files", "operation", "prefs"),
    [
        pytest.param({**_PACKAGE, "b/keep.txt": b"k"}, _rename_imported("b"), {}, id="package-onto-folder"),
        pytest.param({**_MODULE, "b.py": b"B = 2\n"}, _rename_imported("b"), {}, id="module-onto-module"),
        pytest.param({**_MODULE, "b/__init__.py": b""}, _rename_imported("b"), {}, id="module-onto-package-name"),
        pytest.param({**_PACKAGE, "b.py": b"B = 2\n"}, _rename_imported("b"), {}, id="package-onto-module-name"),
        pytest.param({**_MODULE, **_HOLDER, "p/a.py": b"OLD = 1\n"}, _move("a.py", "p"), {}, id="move-onto-module"),
        pytest.param({**_PACKAGE, **_HOLDER, "p/a/x.txt": b"x"}, _move("a", "p"), {}, id="move-package-onto-folder"),
        pytest.param({**_MODULE, **_HOLDER, "p/a/__init__.py": b""}, _move("a.py", "p"), {}, id="move-beside-package"),
        pytest.param({**_PACKAGE, "a/sub/__init__.py": b""}, _move("a", "a/sub"), {}, id="move-into-itself"),
        pytest.param(
            {**_MODULE, "b.py": b"B = 2\n"},
            _rename_imported("b"),
            {"ignored_resources": ["b.py"]},
            id="ignored-destination",
        ),
        pytest.param({**_MODULE, "a/x.txt": b"x"}, _to_package, {}, id="package-conversion-onto-folder"),
    ],
)
async def test_occupied_destination_is_refused_before_any_write(
    tmp_path: Path, files: dict[str, bytes], operation: _Operation, prefs: dict[str, object], apply: bool
) -> None:
    """Preview and apply refuse alike; nothing on disk changes, line endings included."""
    _write(tmp_path, files)
    before = _tree(tmp_path)
    backend = _backend(tmp_path, **prefs)

    with pytest.raises(ToolInputError, match=_TAKEN):
        await operation(backend, tmp_path, apply)

    assert _tree(tmp_path) == before


_TAKEN_MODULE = {**_MODULE, "b.py": b"B = 2\n"}


@pytest.mark.asyncio
async def test_transaction_refuses_an_occupied_destination_and_restores_line_endings(tmp_path: Path) -> None:
    """A later step's refusal rewinds the earlier steps to their original bytes."""
    _write(tmp_path, {**_TAKEN_MODULE, "mod.py": b"value = 1\r\nprint(value)\n"})
    before = _tree(tmp_path)
    backend = _backend(tmp_path)

    outcome = await backend.apply_transaction(
        [
            ("rename_symbol", {"file_path": str(tmp_path / "mod.py"), "line": 0, "character": 0, "new_name": "count"}),
            ("rename_symbol", {"file_path": str(tmp_path / "use.py"), "line": 0, "character": 7, "new_name": "b"}),
        ]
    )

    assert outcome["committed"] is False
    assert outcome["failed_index"] == 1
    assert _TAKEN in outcome["error"]
    assert _tree(tmp_path) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
async def test_multi_project_rename_refuses_an_occupied_destination(tmp_path: Path, apply: bool) -> None:
    root, other = tmp_path / "main", tmp_path / "other"
    _write(root, _TAKEN_MODULE)
    _write(other, {"o.py": b"x = 1\n"})
    before = _tree(tmp_path)
    backend = _backend(root)

    with pytest.raises(ToolInputError, match=_TAKEN):
        await backend.multi_project_rename([str(other)], str(root / "use.py"), 0, 7, "b", apply=apply)

    assert _tree(tmp_path) == before


@pytest.mark.asyncio
async def test_change_stack_refuses_an_occupied_destination(tmp_path: Path) -> None:
    _write(tmp_path, _TAKEN_MODULE)
    before = _tree(tmp_path)
    backend = _backend(tmp_path)
    await backend.begin_change_stack()

    with pytest.raises(ToolInputError, match=_TAKEN):
        await backend.rename(str(tmp_path / "use.py"), 0, 7, "b", apply=True)
    await backend.rollback_change_stack()

    assert _tree(tmp_path) == before


@pytest.mark.asyncio
async def test_redo_refuses_a_destination_taken_since_the_undo(tmp_path: Path) -> None:
    _write(tmp_path, {**_MODULE, **_HOLDER})
    backend = _backend(tmp_path)
    await backend.move_module(str(tmp_path / "a.py"), str(tmp_path / "p"), apply=True)
    await backend.undo()
    _write(tmp_path, {"p/a.py": b"NEW = 1\n"})
    before = _tree(tmp_path)

    with pytest.raises(ToolInputError, match=_TAKEN):
        await backend.redo()

    assert _tree(tmp_path) == before


@pytest.mark.asyncio
async def test_redo_allows_a_move_that_fills_a_path_an_earlier_move_vacates(tmp_path: Path) -> None:
    """``b.py`` is moved away and ``a.py`` takes its name within one history entry."""
    _write(tmp_path, {"a.py": b"A = 1\n", "b.py": b"B = 2\n", "ua.py": b"import a\n", "ub.py": b"import b\n"})
    backend = _backend(tmp_path)
    await backend.begin_change_stack()
    await backend.rename(str(tmp_path / "ub.py"), 0, 7, "c", apply=True)
    await backend.rename(str(tmp_path / "ua.py"), 0, 7, "b", apply=True)
    await backend.commit_change_stack()
    after = _tree(tmp_path)
    await backend.undo()

    await backend.redo()

    assert _tree(tmp_path) == after


_FIX_FILES = {"Mod.py": b"x = 1\n", "u.py": b"import Mod\n"}


async def _seed_history(backend: RopeBackend, root: Path) -> Any:
    for line in range(2):
        params = {"file_path": str(root / "keep.py"), "line": line, "character": 0, "new_name": f"var{line}"}
        assert (await backend.apply_transaction([("rename_symbol", params)]))["committed"]
    await backend.undo()
    history = backend._require_project().history
    assert len(history.undo_list) == len(history.redo_list) == 1
    return history


@pytest.mark.asyncio
async def test_fix_module_names_preview_never_writes_or_discards_redo(tmp_path: Path) -> None:
    _write(tmp_path, {**_FIX_FILES, "keep.py": b"a = 1\nb = 2\n"})
    backend = _backend(tmp_path)
    history = await _seed_history(backend, tmp_path)
    undo, redo = list(history.undo_list), list(history.redo_list)
    before = _tree(tmp_path)
    fs = backend._require_project().fscommands
    with (
        patch.object(tempfile, "tempdir", str(tmp_path)),
        patch.object(os, "mkdir", wraps=os.mkdir) as mkdir,
        patch.object(fs, "write", wraps=fs.write) as write,
        patch.object(fs, "move", wraps=fs.move) as move,
    ):
        result = await backend.fix_module_names(apply=False)
    assert not write.called and not move.called
    assert not any(Path(call.args[0]).is_relative_to(tmp_path) for call in mkdir.call_args_list)
    assert _tree(tmp_path) == before
    assert (history.undo_list, history.redo_list) == (undo, redo)
    assert [(e.file_path, e.new_text) for e in result.edits] == [(str(tmp_path / "u.py"), "import mod\n")]
    assert [(op.path, op.new_path) for op in result.file_operations] == [
        (str(tmp_path / "Mod.py"), str(tmp_path / "mod.py"))
    ]
    await backend.redo()
    assert (tmp_path / "keep.py").read_text() == "var0 = 1\nvar1 = 2\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("shadowed", [False, True])
async def test_fix_module_names_resolves_ignored_source_folder(tmp_path: Path, shadowed: bool) -> None:
    (tmp_path / "venv").mkdir()
    files = {**_FIX_FILES, **({"venv/Mod.py": b"x = 2\n"} if shadowed else {})}
    _write(tmp_path, files)
    backend = _backend(tmp_path, source_folders=["venv"], ignored_resources=["venv"])
    before = _tree(tmp_path)
    result = await backend.fix_module_names(apply=False)
    assert _tree(tmp_path) == before
    assert len(result.file_operations) == 1
    assert [e.new_text for e in result.edits] == ([] if shadowed else ["import mod\n"])
    await backend.fix_module_names(apply=True)
    before["mod.py"] = before.pop("Mod.py")
    if not shadowed:
        before["u.py"] = b"import mod\n"
    assert _tree(tmp_path) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["content", "new-importer", "directory", "add-shadow", "remove-shadow"])
async def test_fix_module_names_refuses_stale_inputs(
    tmp_path: Path, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "venv").mkdir()
    if change == "directory":
        (tmp_path / "Mod").mkdir()
    if change == "remove-shadow":
        _write(tmp_path, {"venv/Mod.py": b"x = 2\n"})
    _write(tmp_path, {**_FIX_FILES, "keep.py": b"a = 1\nb = 2\n"})
    backend = _backend(tmp_path, source_folders=["venv"], ignored_resources=["venv"])
    history = await _seed_history(backend, tmp_path)
    undo, redo = list(history.undo_list), list(history.redo_list)
    original = WorkspaceRename.get_changes
    expected = {}

    def rename(*args: Any, **kwargs: Any) -> Any:
        changes = original(*args, **kwargs)
        if change == "content":
            _write(tmp_path, {"u.py": b"import Mod\nx = 2\n"})
        elif change == "new-importer":
            _write(tmp_path, {"src/new.py": b"import Mod\n"})
        elif change == "directory":
            (tmp_path / "Mod").rmdir()
        elif change == "add-shadow":
            _write(tmp_path, {"venv/Mod.py": b"x = 2\n"})
        else:
            (tmp_path / "venv/Mod.py").unlink()
        expected.update(_tree(tmp_path))
        return changes

    monkeypatch.setattr(WorkspaceRename, "get_changes", rename)
    with pytest.raises(RopeError, match="changed"):
        await backend.fix_module_names(apply=True)
    assert expected and _tree(tmp_path) == expected
    assert (history.undo_list, history.redo_list) == (undo, redo)


@pytest.mark.asyncio
async def test_refused_fix_module_names_keeps_history_and_line_endings(tmp_path: Path) -> None:
    """One rename can proceed and one cannot: neither is kept and earlier history survives."""
    _write(
        tmp_path,
        {
            "keep.py": b"value = 1\n",
            "Aaa.py": b"a = 1\n",
            "Zzz.py": b"z = 1\n",
            "zzz/__init__.py": b"",
            "u.py": b"import Aaa\r\nimport Zzz\n",
        },
    )
    backend = _backend(tmp_path)
    await backend.apply_transaction(
        [("rename_symbol", {"file_path": str(tmp_path / "keep.py"), "line": 0, "character": 0, "new_name": "other"})]
    )
    before = _tree(tmp_path)

    for apply in (False, True):
        with pytest.raises(ToolInputError, match=_TAKEN):
            await backend.fix_module_names(apply=apply)

    assert _tree(tmp_path) == before
    assert len(await backend.get_history()) == 1


@pytest.mark.asyncio
async def test_fix_module_names_renames_a_lone_package_by_case(tmp_path: Path) -> None:
    _write(tmp_path, {"Pkg/__init__.py": b"", "Pkg/Mod.py": b"x = 1\n", "u.py": b"import Pkg.Mod\n"})
    before = _tree(tmp_path)
    backend = _backend(tmp_path)

    await backend.fix_module_names(apply=False)
    assert _tree(tmp_path) == before

    await backend.fix_module_names(apply=True)
    renamed = {"pkg": None, "pkg/__init__.py": b"", "pkg/mod.py": b"x = 1\n", "u.py": b"import pkg.mod\n"}
    assert _tree(tmp_path) == renamed


@pytest.fixture
def case_sensitive_root(tmp_path: Path) -> Path:
    """A folder in which names differing only in case are different entries."""
    root = tmp_path / "cs"
    root.mkdir()
    if sys.platform == "win32":
        result = subprocess.run(
            ["fsutil", "file", "setCaseSensitiveInfo", str(root), "enable"], capture_output=True, text=True, check=False
        )
        if result.returncode:
            pytest.skip(f"fsutil cannot make a case-sensitive folder: {result.stdout.strip()}")
    return root


@pytest.mark.asyncio
async def test_fix_module_names_distinguishes_case_twin_importers(case_sensitive_root: Path) -> None:
    root = case_sensitive_root
    files = {"Foo/a.py": b"import Mod\nx = 1\n", "foo/a.py": b"import Mod\nx = 2\n"}
    _write(root, {"Mod.py": b"", **files})
    backend = _backend(root)
    before = _tree(root)
    result = await backend.fix_module_names(apply=False)
    assert _tree(root) == before
    expected = {name: data.replace(b"Mod", b"mod") for name, data in files.items()}
    assert {e.file_path: e.new_text.encode() for e in result.edits} == {
        str(root / name): data for name, data in expected.items()
    }
    await backend.fix_module_names(apply=True)
    assert _tree(root) == {"Foo": None, "foo": None, "mod.py": b"", **expected}


@pytest.mark.asyncio
async def test_fix_module_names_projects_configured_sources(
    case_sensitive_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = case_sensitive_root / "ws"
    settings = b'[tool.rope]\nsource_folders=["Pkg/src"]\n'
    _write(case_sensitive_root, {"pytool.toml": settings})
    monkeypatch.setattr(platformdirs, "user_config_dir", lambda *args, **kwargs: str(case_sensitive_root))
    _write(root, {"Pkg/__init__.py": b"", "Pkg/src/a.py": b"x = 1\n"})
    backend = _backend(root)
    before = _tree(root)
    result = await backend.fix_module_names(apply=False)
    assert result.file_operations and _tree(root) == before
    await backend.fix_module_names(apply=True)
    assert _tree(root) == {name.replace("Pkg", "pkg"): data for name, data in before.items()}
    assert (case_sensitive_root / "pytool.toml").read_bytes() == settings


@pytest.mark.asyncio
async def test_fix_module_names_does_not_nest_a_package_into_its_case_twin(case_sensitive_root: Path) -> None:
    _write(case_sensitive_root, {"Pkg/__init__.py": b"A = 1\n", "pkg/__init__.py": b"B = 2\n"})
    before = _tree(case_sensitive_root)
    backend = _backend(case_sensitive_root)

    for apply in (False, True):
        with pytest.raises(ToolInputError, match=_TAKEN):
            await backend.fix_module_names(apply=apply)

    assert _tree(case_sensitive_root) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["preview", "apply", "change-stack"])
async def test_fix_module_names_over_several_renames(case_sensitive_root: Path, mode: str) -> None:
    """A later rename edits a file under the name an earlier one gave it, which is not on disk afterwards."""
    _write(case_sensitive_root, {"Aaa.py": b"import Bbb\nx = Bbb.y\n", "Bbb.py": b"import Aaa\ny = 1\n"})
    before = _tree(case_sensitive_root)
    backend = _backend(case_sensitive_root)
    if mode == "change-stack":
        await backend.begin_change_stack()

    result = await backend.fix_module_names(apply=mode != "preview")

    assert result.edits
    after = {
        name: None if content is None else content.replace(b"\r\n", b"\n")
        for name, content in _tree(case_sensitive_root).items()
    }
    if mode == "preview":
        assert after == before
    else:
        assert after == {"aaa.py": b"import bbb\nx = bbb.y\n", "bbb.py": b"import aaa\ny = 1\n"}


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["hard", "dangling"])
async def test_rename_onto_a_link_is_refused(tmp_path: Path, link: str) -> None:
    """A hard link to the source and a link to nowhere are both existing entries."""
    _write(tmp_path, _MODULE)
    try:
        if link == "hard":
            os.link(tmp_path / "a.py", tmp_path / "b.py")
        else:
            os.symlink(tmp_path / "nowhere", tmp_path / "b.py")
    except OSError as exc:
        pytest.skip(f"cannot create a {link} link here: {exc}")
    backend = _backend(tmp_path)

    with pytest.raises(ToolInputError, match=_TAKEN):
        await backend.rename(str(tmp_path / "use.py"), 0, 7, "b", apply=True)

    assert (tmp_path / "a.py").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("files", "operation"),
    [
        pytest.param(_MODULE, _rename_imported("A"), id="case-only-module"),
        pytest.param(_PACKAGE, _rename_imported("A"), id="case-only-package"),
        pytest.param({**_MODULE, **_HOLDER}, _move("a.py", "p"), id="move-module"),
        pytest.param({**_PACKAGE, **_HOLDER}, _move("a", "p"), id="move-package"),
        pytest.param(_MODULE, _to_package, id="module-to-package"),
    ],
)
async def test_free_destination_applies_and_undoes(
    tmp_path: Path, files: dict[str, bytes], operation: _Operation
) -> None:
    _write(tmp_path, files)
    before = _tree(tmp_path)
    backend = _backend(tmp_path)

    await operation(backend, tmp_path, True)
    assert _tree(tmp_path).keys() != before.keys()

    await backend.undo()
    assert _tree(tmp_path).keys() == before.keys()


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout


@pytest.mark.asyncio
@pytest.mark.parametrize("tracked", [True, False], ids=["tracked", "untracked"])
@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
async def test_move_in_a_git_folder_leaves_the_index_alone(tmp_path: Path, tracked: bool) -> None:
    """rope moves files itself: nothing is staged, and undo leaves no folder behind."""
    _write(tmp_path, {"a.py": b"A = 1\n"})
    _git(tmp_path, "init", "-q")
    if tracked:
        _git(tmp_path, "add", "a.py")
    index = _git(tmp_path, "ls-files", "--stage")
    before = _tree(tmp_path)
    backend = _backend(tmp_path)

    await backend.module_to_package(str(tmp_path / "a.py"), apply=True)
    assert _git(tmp_path, "ls-files", "--stage") == index
    assert (tmp_path / "a" / "__init__.py").is_file()

    await backend.undo()
    assert _git(tmp_path, "ls-files", "--stage") == index
    assert _tree(tmp_path) == before
