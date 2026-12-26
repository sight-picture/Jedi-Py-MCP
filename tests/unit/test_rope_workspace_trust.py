"""Rope takes no settings or saved data from the workspace (ADR 0022)."""

from __future__ import annotations

import pickle
from pathlib import Path

import platformdirs
import pytest

from python_refactor_mcp.backends.rope_backend import RopeBackend
from python_refactor_mcp.config import ServerConfig


def _backend(root: Path) -> RopeBackend:
    backend = RopeBackend(
        ServerConfig(
            workspace_root=root,
            python_executable=Path("python"),
            venv_path=None,
            pyright_executable="pyright-langserver",
            pyrightconfig_path=None,
            rope_prefs={},
        )
    )
    backend.initialize()
    return backend


def _plant_config_module(root: Path, marker: Path) -> None:
    """Give *root* a rope config module whose only effect is creating *marker*."""
    folder = root / ".ropeproject"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.py").write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")


async def _open_workspace(tmp_path: Path, marker: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    _plant_config_module(root, marker)
    _backend(root).close()


async def _multi_project_root(tmp_path: Path, marker: Path) -> None:
    provider_root, consumer_root = tmp_path / "provider", tmp_path / "consumer"
    provider_root.mkdir()
    consumer_root.mkdir()
    provider = provider_root / "library.py"
    provider.write_text("class Widget:\n    pass\n", encoding="utf-8")
    (consumer_root / "app.py").write_text("from library import Widget\n", encoding="utf-8")
    _plant_config_module(consumer_root, marker)
    backend = _backend(provider_root)
    try:
        await backend.multi_project_rename([str(consumer_root)], str(provider), 0, 7, "Gadget")
    finally:
        backend.close()


async def _split_module_copy(tmp_path: Path, marker: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    source = root / "source.py"
    source.write_text("def one():\n    return 1\n\n\ndef two():\n    return 2\n", encoding="utf-8")
    targets = [root / "first.py", root / "second.py"]
    for target in targets:
        target.write_text("", encoding="utf-8")
    backend = _backend(root)
    try:
        # Planted after open, so only the temporary planning copy could load it.
        _plant_config_module(root, marker)
        await backend.split_module(str(source), {str(targets[0]): ["one"], str(targets[1]): ["two"]}, apply=False)
    finally:
        backend.close()


@pytest.mark.parametrize("use", [_open_workspace, _multi_project_root, _split_module_copy])
async def test_rope_does_not_run_the_workspace_config_module(tmp_path: Path, use) -> None:
    marker = tmp_path / "config-ran"

    await use(tmp_path, marker)

    assert not marker.exists()


async def test_history_is_neither_loaded_from_nor_written_to_the_workspace(tmp_path: Path) -> None:
    module = tmp_path / "m.py"
    module.write_text("x = 1\n", encoding="utf-8")
    saved = tmp_path / ".ropeproject" / "history"
    saved.parent.mkdir()
    # One inert saved entry in rope's on-disk shape: ([undo entries], [redo entries]).
    planted = pickle.dumps(([("ChangeSet", ("saved entry", [], 0.0))], []), 2)
    saved.write_bytes(planted)

    backend = _backend(tmp_path)
    try:
        assert await backend.get_history() == []
        # A file operation is applied through rope, so it enters the history.
        await backend.module_to_package(str(module), apply=True)
        assert len(await backend.get_history()) == 1
        await backend.undo()
        assert module.is_file()
        await backend.redo()
        assert (tmp_path / "m" / "__init__.py").is_file()
    finally:
        backend.close()
    # A rebuilt backend is what a restart or a workspace eviction produces.
    rebuilt = _backend(tmp_path)
    try:
        assert await rebuilt.get_history() == []
    finally:
        rebuilt.close()

    assert saved.read_bytes() == planted
    assert [entry.name for entry in saved.parent.iterdir()] == ["history"]


async def test_project_rope_settings_are_ignored(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.rope]\nignored_resources = []\nextension_modules = ["planted"]\n', encoding="utf-8"
    )

    backend = _backend(tmp_path)
    try:
        prefs = backend._require_project().prefs
        assert ".venv" in prefs.ignored_resources
        assert prefs.extension_modules == []
    finally:
        backend.close()


async def test_user_level_rope_settings_still_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_dir, root = tmp_path / "user", tmp_path / "ws"
    user_dir.mkdir()
    root.mkdir()
    (user_dir / "pytool.toml").write_text("[tool.rope]\nmax_history_items = 7\n", encoding="utf-8")
    monkeypatch.setattr(platformdirs, "user_config_dir", lambda *args, **kwargs: str(user_dir))

    backend = _backend(root)
    try:
        assert backend._require_project().prefs.max_history_items == 7
    finally:
        backend.close()
