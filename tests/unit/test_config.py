"""Unit tests for configuration discovery."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from python_refactor_mcp.config import (
    DEFAULT_TOOL_PROFILE,
    TOOL_PROFILE_ENV,
    discover_config,
    discover_max_workspaces,
    discover_tool_profile,
)
from python_refactor_mcp.errors import ConfigError
from python_refactor_mcp.util.python_detect import detect_python
from python_refactor_mcp.util.shared import is_network_or_device_path


def test_discover_config_detects_local_venv(tmp_path: Path) -> None:
    """Prefer local .venv interpreter when present."""
    workspace = tmp_path / "workspace"
    venv_python = workspace / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True, exist_ok=True)
    venv_python.write_text("", encoding="utf-8")

    config = discover_config(workspace)
    assert config.venv_path is not None
    assert config.python_executable == venv_python


def test_discover_config_detects_pyrightconfig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve pyrightconfig path and fallback Python from PATH."""
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "pyrightconfig.json").write_text("{}", encoding="utf-8")

    fake_python = workspace / "python.exe"
    fake_python.write_text("", encoding="utf-8")

    def which_override(command: str) -> str | None:
        """Return only the fake python path for the python command."""
        if command == "python":
            return str(fake_python)
        return None

    monkeypatch.setattr("python_refactor_mcp.util.python_detect.shutil.which", which_override)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)

    config = discover_config(workspace)
    assert config.pyrightconfig_path == workspace / "pyrightconfig.json"
    assert config.python_executable == fake_python


def test_discover_config_invalid_workspace_raises(tmp_path: Path) -> None:
    """Raise ConfigError for non-directory workspace roots."""
    missing_workspace = tmp_path / "missing"
    with pytest.raises(ConfigError):
        discover_config(missing_workspace)


def _detect_with_mock_paths(
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
    *,
    poetry_path: str | None,
    virtual_env: str | None,
    local_venv: Path | None,
) -> tuple[tuple[Path, Path | None], list[tuple[str, Path]], list[tuple[str, Path]]]:
    """Script fixture paths without allowing discovery to probe the filesystem."""
    pyproject = workspace / "pyproject.toml"
    path_python = workspace / "path-python"
    workspace_venvs = (workspace / ".venv", workspace / "venv")
    local_python = _mock_venv_python(local_venv) if local_venv is not None else None
    probes: list[tuple[str, Path]] = []
    unexpected: list[tuple[str, Path]] = []

    def is_dir(path: Path) -> bool:
        probes.append(("is_dir", path))
        if path == local_venv:
            return True
        if path not in workspace_venvs:
            unexpected.append(("is_dir", path))
        return False

    def exists(path: Path) -> bool:
        probes.append(("exists", path))
        if path == pyproject:
            return poetry_path is not None
        if path == local_python:
            return True
        unexpected.append(("exists", path))
        return False

    def read_text(path: Path, *, encoding: str) -> str:
        probes.append(("read_text", path))
        if path == pyproject and poetry_path is not None and encoding == "utf-8":
            return f"[tool.poetry.virtualenvs]\npath = '{poetry_path}'\n"
        unexpected.append(("read_text", path))
        return ""

    def resolve(path: Path, *, strict: bool = False) -> Path:
        unexpected.append(("resolve", path))
        return path

    def which(command: str) -> str | None:
        assert command in ("python3", "python")
        return str(path_python) if command == "python" else None

    with monkeypatch.context() as patch:
        if virtual_env is None:
            patch.delenv("VIRTUAL_ENV", raising=False)
        else:
            patch.setenv("VIRTUAL_ENV", virtual_env)
        patch.setattr(Path, "is_dir", is_dir)
        patch.setattr(Path, "exists", exists)
        patch.setattr(Path, "read_text", read_text)
        patch.setattr(Path, "resolve", resolve)
        patch.setattr(shutil, "which", which)
        result = detect_python(workspace)
    return result, probes, unexpected


def _mock_venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


@pytest.mark.skipif(os.name != "nt", reason="UNC and device namespaces use Windows path rules")
@pytest.mark.parametrize("source", ["poetry", "environment"])
@pytest.mark.parametrize(
    "candidate",
    [
        pytest.param(r"\\mock-host\mock-share\venv", id="unc"),
        pytest.param(r"\\.\mock-device", id="device"),
    ],
)
def test_detect_python_skips_network_or_device_venv_candidates(
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    candidate: str,
) -> None:
    assert is_network_or_device_path(candidate)
    workspace = Path(r"C:\mock-workspace")
    fallback_venv = workspace / "fallback-venv"
    expected: tuple[Path, Path | None]
    if source == "poetry":
        result, _, unexpected = _detect_with_mock_paths(
            monkeypatch,
            workspace,
            poetry_path=candidate,
            virtual_env=str(fallback_venv),
            local_venv=fallback_venv,
        )
        expected = (_mock_venv_python(fallback_venv), fallback_venv)
    else:
        result, _, unexpected = _detect_with_mock_paths(
            monkeypatch,
            workspace,
            poetry_path=None,
            virtual_env=candidate,
            local_venv=None,
        )
        expected = (workspace / "path-python", None)
    assert not unexpected
    assert result == expected


@pytest.mark.parametrize("source", ["poetry", "environment"])
@pytest.mark.parametrize(
    "candidate_kind",
    [
        "absolute",
        "relative",
        pytest.param(
            "extended",
            marks=pytest.mark.skipif(os.name != "nt", reason="extended local drives use Windows path rules"),
        ),
    ],
)
def test_detect_python_accepts_local_venv_candidates(
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    candidate_kind: str,
) -> None:
    workspace = Path(r"C:\mock-workspace" if os.name == "nt" else "/mock-workspace")
    if candidate_kind == "extended":
        candidate = Path(r"\\?\C:\mock-venv")
    elif candidate_kind == "absolute":
        candidate = workspace.parent / "mock-venv"
    else:
        candidate = Path("mock-venv")
    expected_venv = workspace / candidate if source == "poetry" and not candidate.is_absolute() else candidate
    expected_python = _mock_venv_python(expected_venv)
    result, probes, unexpected = _detect_with_mock_paths(
        monkeypatch,
        workspace,
        poetry_path=str(candidate) if source == "poetry" else None,
        virtual_env=str(candidate) if source == "environment" else None,
        local_venv=expected_venv,
    )
    assert not unexpected
    assert result == (expected_python, expected_venv)
    assert probes[-2:] == [("is_dir", expected_venv), ("exists", expected_python)]


def test_discover_tool_profile_defaults_to_refactoring(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default server surface is the curated refactoring profile."""
    monkeypatch.delenv(TOOL_PROFILE_ENV, raising=False)
    assert discover_tool_profile() == DEFAULT_TOOL_PROFILE == "refactoring"


def test_discover_tool_profile_normalizes_explicit_value() -> None:
    """Profile selection is whitespace- and case-insensitive."""
    assert discover_tool_profile(" Analysis ") == "analysis"


def test_discover_tool_profile_rejects_unknown_value() -> None:
    """An unknown profile fails closed with the configuration key."""
    with pytest.raises(ConfigError, match=TOOL_PROFILE_ENV):
        discover_tool_profile("full")


@pytest.mark.parametrize("value", ["0", "-1", "many"])
def test_discover_max_workspaces_rejects_invalid_values(value: str) -> None:
    """The workspace cache limit reports a stable config error."""
    with pytest.raises(ConfigError, match="MAX_WORKSPACES"):
        discover_max_workspaces(value)


def test_discover_max_workspaces_accepts_positive_integer() -> None:
    """A positive workspace cache limit is returned unchanged."""
    assert discover_max_workspaces("5") == 5
