"""Regression coverage for the standalone rope change-stack lifecycle."""

from __future__ import annotations

import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from python_refactor_mcp.backends.rope_backend import RopeBackend
from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.errors import ToolInputError


def _backend(tmp_path: Path) -> RopeBackend:
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = RopeBackend(config)
    backend.initialize()
    return backend


@pytest.mark.asyncio
async def test_rollback_change_stack_restores_original_bytes(tmp_path: Path) -> None:
    module = tmp_path / "sample.py"
    original = "value = 1\nprint(value)\n"
    module.write_text(original, encoding="utf-8")
    original_bytes = module.read_bytes()
    backend = _backend(tmp_path)

    await backend.begin_change_stack()
    await backend.rename(str(module), 0, 0, "count", apply=True)
    assert module.read_text(encoding="utf-8") != original

    await backend.rollback_change_stack()

    assert module.read_bytes() == original_bytes


@pytest.mark.asyncio
async def test_commit_change_stack_keeps_changes_and_returns_edits(tmp_path: Path) -> None:
    module = tmp_path / "sample.py"
    module.write_text("value = 1\nprint(value)\n", encoding="utf-8")
    backend = _backend(tmp_path)

    await backend.begin_change_stack()
    await backend.rename(str(module), 0, 0, "count", apply=True)
    result = await backend.commit_change_stack()

    assert result.applied is True
    assert result.edits
    assert result.files_affected == [str(module.resolve())]
    assert module.read_text(encoding="utf-8") == "count = 1\nprint(count)\n"


@pytest.mark.asyncio
async def test_begin_change_stack_rejects_nested_stack(tmp_path: Path) -> None:
    backend = _backend(tmp_path)
    await backend.begin_change_stack()

    with pytest.raises(ToolInputError, match="already active"):
        await backend.begin_change_stack()

    await backend.rollback_change_stack()


_SRC = b"value = 1\nprint(value)\n"
_Step = Callable[[RopeBackend, Path], Awaitable[object]]


def _project(tmp_path: Path, files: dict[str, bytes]) -> RopeBackend:
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return _backend(tmp_path)


def _tree(root: Path) -> dict[str, bytes]:
    """Every file below *root* by its on-disk (case-preserving) relative name, rope and cache folders apart."""
    skip = {".ropeproject", "__pycache__"}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not skip & set(path.parts)
    }


def _append(path: Path, line: bytes) -> None:
    path.write_bytes(path.read_bytes() + line)


async def _rename_value(backend: RopeBackend, root: Path, new_name: str = "count") -> None:
    await backend.rename(str(root / "a.py"), 0, 0, new_name, apply=True)


def _rename_step(path: Path, new_name: str, line: int = 0) -> tuple[str, dict[str, object]]:
    return ("rename_symbol", {"file_path": str(path), "line": line, "character": 0, "new_name": new_name})


@pytest.mark.asyncio
async def test_commit_keeps_a_write_made_after_a_stacked_change(tmp_path: Path) -> None:
    """Commit records the stack and never writes: a later write to a touched file survives."""
    backend = _project(tmp_path, {"a.py": _SRC})
    await backend.begin_change_stack()
    await _rename_value(backend, tmp_path)
    _append(tmp_path / "a.py", b"# outside\n")

    result = await backend.commit_change_stack()

    assert (tmp_path / "a.py").read_bytes().splitlines() == [b"count = 1", b"print(count)", b"# outside"]
    assert [edit.new_text for edit in result.edits] == ["count = 1\nprint(count)\n"]


@pytest.mark.asyncio
async def test_commit_reports_a_file_moved_and_edited_in_the_stack(tmp_path: Path) -> None:
    backend = _project(tmp_path, {"mod.py": _SRC})
    await backend.begin_change_stack()
    await backend.module_to_package(str(tmp_path / "mod.py"), apply=True)
    moved = tmp_path / "mod" / "__init__.py"
    await backend.rename(str(moved), 0, 0, "count", apply=True)

    result = await backend.commit_change_stack()

    assert [Path(edit.file_path) for edit in result.edits] == [moved.resolve()]
    assert result.files_affected == [str(moved.resolve())]


@pytest.mark.asyncio
async def test_undo_stops_at_the_start_of_the_stack(tmp_path: Path) -> None:
    """Undo cannot consume history from before the stack, so rollback leaves a committed stack alone."""
    backend = _project(tmp_path, {"a.py": _SRC, "b.py": b"other = 1\n"})
    await backend.begin_change_stack()
    await backend.rename(str(tmp_path / "b.py"), 0, 0, "kept", apply=True)
    await backend.commit_change_stack()
    await backend.begin_change_stack()
    await _rename_value(backend, tmp_path)

    with pytest.raises(ToolInputError, match="change stack is active"):
        await backend.undo(2)
    await backend.undo()
    with pytest.raises(ToolInputError, match="change stack is active"):
        await backend.undo()
    await backend.rollback_change_stack()

    assert _tree(tmp_path) == {"a.py": _SRC, "b.py": b"kept = 1\n"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("commit_change_stack", {"a.py": b"count = 1\nprint(count)\n", "b.py": b"tx = 1\n"}),
        ("rollback_change_stack", {"a.py": _SRC, "b.py": b"other = 1\n"}),
    ],
)
async def test_transaction_inside_a_stack_follows_the_stack(
    tmp_path: Path, finish: str, expected: dict[str, bytes]
) -> None:
    backend = _project(tmp_path, {"a.py": _SRC, "b.py": b"other = 1\n"})
    await backend.begin_change_stack()
    await _rename_value(backend, tmp_path)
    await backend.apply_transaction([_rename_step(tmp_path / "b.py", "tx")])

    await getattr(backend, finish)()

    assert _tree(tmp_path) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["commit_change_stack", "rollback_change_stack"])
async def test_stack_longer_than_the_history_limit(tmp_path: Path, finish: str) -> None:
    """rope keeps 32 history entries; a longer stack must still commit or roll back whole."""
    backend = _project(tmp_path, {"a.py": _SRC})
    await backend.begin_change_stack()
    for index in range(40):
        await _rename_value(backend, tmp_path, f"v{index}")

    await getattr(backend, finish)()

    if finish == "commit_change_stack":
        assert _tree(tmp_path) == {"a.py": b"v39 = 1\nprint(v39)\n"}
        await backend.undo()
    assert _tree(tmp_path) == {"a.py": _SRC}


@pytest.mark.asyncio
async def test_transaction_abort_beyond_the_history_limit(tmp_path: Path) -> None:
    source = "".join(f"n{index} = {index}\n" for index in range(40)).encode()
    backend = _project(tmp_path, {"a.py": source})
    steps = [_rename_step(tmp_path / "a.py", f"m{index}", index) for index in range(36)]

    outcome = await backend.apply_transaction([*steps, _rename_step(tmp_path / "a.py", "x", 99)])

    assert (outcome["committed"], outcome["failed_index"]) == (False, 36)
    assert _tree(tmp_path) == {"a.py": source}


@pytest.mark.asyncio
async def test_apply_that_changes_nothing_does_not_widen_rollback(tmp_path: Path) -> None:
    backend = _project(tmp_path, {"a.py": _SRC, "b.py": b"other = 1\n"})
    await backend.begin_change_stack()
    await backend.rename(str(tmp_path / "b.py"), 0, 0, "kept", apply=True)
    await backend.commit_change_stack()
    await backend.begin_change_stack()
    await _rename_value(backend, tmp_path, "value")

    await backend.rollback_change_stack()

    assert _tree(tmp_path) == {"a.py": _SRC, "b.py": b"kept = 1\n"}


@pytest.mark.asyncio
async def test_rollback_refuses_to_overwrite_an_outside_edit(tmp_path: Path) -> None:
    backend = _project(tmp_path, {"a.py": _SRC, "b.py": b"other = 1\n"})
    await backend.begin_change_stack()
    await _rename_value(backend, tmp_path)
    await backend.rename(str(tmp_path / "b.py"), 0, 0, "two", apply=True)
    _append(tmp_path / "a.py", b"# outside\n")
    edited = _tree(tmp_path)

    with pytest.raises(ToolInputError, match=r"a\.py; nothing was reverted"):
        await backend.rollback_change_stack()

    assert _tree(tmp_path) == edited
    await backend.commit_change_stack()
    assert _tree(tmp_path) == edited


@pytest.mark.asyncio
@pytest.mark.parametrize("revert", ["rollback", "undo_two", "commit_then_undo"])
async def test_outside_edit_between_recorded_changes_survives(tmp_path: Path, revert: str) -> None:
    """The last recorded text matches the disk, but an earlier entry would still restore over the edit."""
    backend = _project(tmp_path, {"a.py": _SRC})
    await backend.begin_change_stack()
    await _rename_value(backend, tmp_path, "v2")
    _append(tmp_path / "a.py", b"OUTSIDE = 1\n")
    await _rename_value(backend, tmp_path, "v3")
    edited = _tree(tmp_path)
    if revert == "commit_then_undo":
        await backend.commit_change_stack()

    with pytest.raises(ToolInputError, match="nothing was reverted"):
        if revert == "rollback":
            await backend.rollback_change_stack()
        else:
            await backend.undo(2 if revert == "undo_two" else 1)

    assert _tree(tmp_path) == edited


@pytest.mark.asyncio
@pytest.mark.parametrize("outside", ["mod/__init__.py", "mod.py"])
async def test_undo_refuses_to_overwrite_an_outside_write(tmp_path: Path, outside: str) -> None:
    """Without a stack: an edit to a recorded file, or a new file at a moved-from path, stops undo."""
    backend = _project(tmp_path, {"mod.py": _SRC})
    await backend.module_to_package(str(tmp_path / "mod.py"), apply=True)
    (tmp_path / outside).write_bytes(b"mine = 1\n")
    edited = _tree(tmp_path)

    with pytest.raises(ToolInputError, match="nothing was reverted"):
        await backend.undo()

    assert _tree(tmp_path) == edited


@pytest.mark.asyncio
@pytest.mark.parametrize("revert", ["rollback_change_stack", "undo"])
async def test_revert_refuses_to_delete_an_unrecorded_file(tmp_path: Path, revert: str) -> None:
    """Undoing a created folder removes its whole tree, so a file added there since stops it."""
    backend = _project(tmp_path, {"mod.py": _SRC})
    if revert == "rollback_change_stack":
        await backend.begin_change_stack()
    await backend.module_to_package(str(tmp_path / "mod.py"), apply=True)
    (tmp_path / "mod" / "__pycache__").mkdir()
    (tmp_path / "mod" / "__pycache__" / "x.cpython-314.pyc").write_bytes(b"")
    added = tmp_path / "mod" / "new.py"
    added.write_bytes(b"z = 1\n")
    edited = _tree(tmp_path)

    with pytest.raises(ToolInputError, match=r"new\.py; nothing was reverted"):
        await getattr(backend, revert)()
    assert _tree(tmp_path) == edited

    added.unlink()
    await getattr(backend, revert)()
    assert _tree(tmp_path) == {"mod.py": _SRC}


async def _move_then_rename(backend: RopeBackend, root: Path) -> None:
    await backend.module_to_package(str(root / "mod.py"), apply=True)
    await backend.rename(str(root / "mod" / "__init__.py"), 0, 0, "count", apply=True)


async def _transaction_then_rename(backend: RopeBackend, root: Path) -> None:
    await backend.apply_transaction([_rename_step(root / "mod.py", "first")])
    await backend.rename(str(root / "mod.py"), 1, 0, "second", apply=True)


async def _case_only_module_rename(backend: RopeBackend, root: Path) -> None:
    await backend.rename(str(root / "use.py"), 0, 7, "mod", apply=True)


async def _module_rename_and_back(backend: RopeBackend, root: Path) -> None:
    await backend.rename(str(root / "use.py"), 0, 7, "other", apply=True)
    await backend.rename(str(root / "use.py"), 0, 7, "Mod", apply=True)
    await backend.rename(str(root / "Mod.py"), 0, 0, "renamed", apply=True)


async def _create_on_a_vacated_path(backend: RopeBackend, root: Path) -> None:
    await backend.rename(str(root / "use.py"), 0, 7, "other", apply=True)
    await backend.generate_code(str(root / "gap.py"), 0, 0, "module", apply=True)


_IMPORTED = {"Mod.py": b"x = 1\n", "use.py": b"import Mod\nprint(Mod.x)\n"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("files", "steps"),
    [
        pytest.param({"mod.py": _SRC}, _move_then_rename, id="move-then-rename"),
        pytest.param({"mod.py": b"value = 1\r\nother = 2\n"}, _transaction_then_rename, id="transaction-then-rename"),
        pytest.param(_IMPORTED, _case_only_module_rename, id="case-only-rename"),
        pytest.param(_IMPORTED, _module_rename_and_back, id="rename-and-back"),
        pytest.param({**_IMPORTED, "gap.py": b"Mod\n"}, _create_on_a_vacated_path, id="create-on-vacated-path"),
    ],
)
async def test_rollback_restores_the_tree(tmp_path: Path, files: dict[str, bytes], steps: _Step) -> None:
    backend = _project(tmp_path, files)
    before = _tree(tmp_path)
    await backend.begin_change_stack()
    await steps(backend, tmp_path)
    assert _tree(tmp_path) != before

    await backend.rollback_change_stack()

    after = _tree(tmp_path)
    if steps is _transaction_then_rename:
        # The transaction reaches the file first, so only rope's newline style is restored.
        after = {name: data.replace(b"\r\n", b"\n") for name, data in after.items()}
        before = {name: data.replace(b"\r\n", b"\n") for name, data in before.items()}
    assert after == before


@pytest.mark.asyncio
async def test_rollback_leaves_nothing_to_redo(tmp_path: Path) -> None:
    """A redo left by an undo inside the stack would bring rolled-back work back."""
    backend = _project(tmp_path, {"a.py": _SRC})
    await backend.begin_change_stack()
    await _rename_value(backend, tmp_path, "first")
    await _rename_value(backend, tmp_path, "second")
    await backend.undo()
    await backend.rollback_change_stack()

    with pytest.raises(ToolInputError, match="nothing to redo"):
        await backend.redo()

    assert _tree(tmp_path) == {"a.py": _SRC}


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["moved_file_deleted", "source_folder_removed"])
@pytest.mark.parametrize("revert", ["rollback", "undo", "commit_then_undo"])
async def test_revert_refuses_when_a_move_cannot_be_undone(tmp_path: Path, revert: str, damage: str) -> None:
    """A moved file or its source folder is gone: refuse up front, not part way through the undo."""
    backend = _project(tmp_path, {"p/__init__.py": b"", "p/m.py": b"x = 1\n", "q/__init__.py": b"", "a.py": _SRC})
    await backend.begin_change_stack()
    await backend.move_module(str(tmp_path / "p" / "m.py"), str(tmp_path / "q"), apply=True)
    await _rename_value(backend, tmp_path)
    if damage == "source_folder_removed":
        shutil.rmtree(tmp_path / "p")
    else:
        (tmp_path / "q" / "m.py").unlink()
    damaged = _tree(tmp_path)
    if revert == "commit_then_undo":
        await backend.commit_change_stack()

    with pytest.raises(ToolInputError, match=r"m\.py; nothing was reverted"):
        if revert == "rollback":
            await backend.rollback_change_stack()
        else:
            await backend.undo(2 if revert == "undo" else 1)

    assert _tree(tmp_path) == damaged
    if revert != "commit_then_undo":
        await backend.commit_change_stack()  # the refused stack is still open


async def _entry(backend: RopeBackend, path: Path, new_name: str) -> None:
    """Rename the first name in *path* as one history entry."""
    await backend.begin_change_stack()
    await backend.rename(str(path), 0, 0, new_name, apply=True)
    await backend.commit_change_stack()


async def _rename_a(backend: RopeBackend, root: Path) -> None:
    await _entry(backend, root / "a.py", "count")


async def _rename_b(backend: RopeBackend, root: Path) -> None:
    await _entry(backend, root / "b.py", "two")


async def _package_a_module(backend: RopeBackend, root: Path) -> None:
    await backend.module_to_package(str(root / "mod.py"), apply=True)


async def _generate_in_package(backend: RopeBackend, root: Path) -> None:
    await backend.generate_code(str(root / "u.py"), 1, 4, "module", apply=True)


_TWO = {"a.py": _SRC, "b.py": b"other = 1\n"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("files", "steps", "damage"),
    [
        pytest.param(_TWO, [_rename_a], lambda root: _append(root / "a.py", b"# mine\n"), id="hand-edit"),
        pytest.param(
            _TWO, [_rename_a, _rename_b], lambda root: _append(root / "b.py", b"# mine\n"), id="later-entry-edited",
        ),
        pytest.param(
            {"mod.py": _SRC}, [_package_a_module], lambda root: (root / "mod.py").unlink(), id="move-source-deleted",
        ),
        pytest.param(
            {**_TWO, "pkg/__init__.py": b"", "u.py": b"import pkg\npkg.newmod\n"},
            [_rename_a, _generate_in_package],
            lambda root: shutil.rmtree(root / "pkg"),
            id="created-file-folder-removed",
        ),
    ],
)
async def test_redo_refuses_over_outside_changes(
    tmp_path: Path, files: dict[str, bytes], steps: list[_Step], damage: Callable[[Path], object],
) -> None:
    """Redo writes nothing when any redone entry would overwrite, recreate or half-apply over an outside change."""
    backend = _project(tmp_path, files)
    for step in steps:
        await step(backend, tmp_path)
    done = _tree(tmp_path)
    await backend.undo(len(steps))
    undone = _tree(tmp_path)
    damage(tmp_path)
    damaged = _tree(tmp_path)

    with pytest.raises(ToolInputError, match="nothing was redone"):
        await backend.redo(len(steps))
    assert _tree(tmp_path) == damaged

    for name, data in undone.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(data)
    await backend.redo(len(steps))  # the refused entries are still there
    assert _tree(tmp_path) == done


async def _same_file_twice(backend: RopeBackend, root: Path) -> None:
    await _entry(backend, root / "a.py", "first")
    await _entry(backend, root / "a.py", "second")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("files", "step", "count"),
    [
        pytest.param({"a.py": b"value = 1\r\nprint(value)\nz = 2\r"}, _same_file_twice, 2, id="same-file-mixed-eol"),
        pytest.param(_IMPORTED, _case_only_module_rename, 1, id="case-only-rename"),
    ],
)
async def test_redo_replays_untouched_history(tmp_path: Path, files: dict[str, bytes], step: _Step, count: int) -> None:
    backend = _project(tmp_path, files)
    await step(backend, tmp_path)
    done = _tree(tmp_path)
    await backend.undo(count)

    await backend.redo(count)

    assert {name: data.splitlines() for name, data in _tree(tmp_path).items()} == {
        name: data.splitlines() for name, data in done.items()
    }
