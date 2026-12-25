"""The server must not run code from its working directory, which MCP hosts set to the workspace."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from python_refactor_mcp.util.subprocess_mgr import SubprocessManager

_SRC = str(Path(__file__).resolve().parents[2] / "src")
_EXE_VARIABLE = "NODEFAULTCURRENTDIRECTORYINEXEPATH"
_SCRIPT_NAME = "python-refactor-mcp.exe" if os.name == "nt" else "python-refactor-mcp"
_CONSOLE_SCRIPT = Path(sys.executable).parent / _SCRIPT_NAME
_TIMEOUT_SECONDS = 60


def _plant_module(directory: Path, name: str) -> Path:
    """Write a module that leaves a marker file when imported; return the marker path."""
    marker = directory / f"{name}.ran"
    (directory / f"{name}.py").write_text(
        "import pathlib\npathlib.Path(__file__).with_suffix('.ran').write_text('ran')\n",
        encoding="utf-8",
    )
    return marker


def _child_env(*removed: str, **added: str) -> dict[str, str]:
    """Return this environment without *removed* (any letter case) and with *added*."""
    dropped = {name.upper() for name in removed}
    return {key: value for key, value in os.environ.items() if key.upper() not in dropped} | added


@pytest.mark.parametrize(
    ("command", "pythonpath"),
    [
        pytest.param([sys.executable, "-m", "python_refactor_mcp"], _SRC, id="module"),
        # A trailing separator is an empty PYTHONPATH entry, which means the working directory.
        pytest.param([sys.executable, "-m", "python_refactor_mcp"], _SRC + os.pathsep, id="module-empty-entry"),
        pytest.param([str(_CONSOLE_SCRIPT)], _SRC + os.pathsep, id="console-script-empty-entry"),
    ],
)
def test_server_startup_does_not_import_working_directory_modules(
    tmp_path: Path, command: list[str], pythonpath: str
) -> None:
    """Both entry points start without importing files named like their imports."""
    markers = [_plant_module(tmp_path, name) for name in ("argparse", "json", "pydantic")]

    result = subprocess.run(
        [*command, "--version"],
        cwd=tmp_path,
        env=_child_env("PYTHONSAFEPATH", PYTHONPATH=pythonpath),
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
    )

    assert [marker.name for marker in markers if marker.exists()] == []
    assert result.returncode == 0, result.stderr


async def test_language_server_child_does_not_import_from_the_callers_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``python -m`` child spawned for the LSP does not inherit the workspace as its import root."""
    marker = _plant_module(tmp_path, "planted_server")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    manager = SubprocessManager()

    process = await manager.start([sys.executable, "-m", "planted_server"])
    try:
        await asyncio.wait_for(process.wait(), _TIMEOUT_SECONDS)
    finally:
        await manager.shutdown()

    assert not marker.exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows searches the working directory for executables")
def test_server_process_does_not_resolve_executables_from_working_directory(tmp_path: Path) -> None:
    """After ``main()``, a bare tool name is not satisfied by a file in the workspace."""
    (tmp_path / "zzprobe.cmd").write_text("@echo planted\n", encoding="utf-8")
    script = (
        "import shutil, sys\n"
        "from python_refactor_mcp import __main__ as cli\n"
        "cli.run_server = lambda _root: print(repr(shutil.which('zzprobe')))\n"
        "sys.argv = ['python-refactor-mcp']\n"
        "cli.main()\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=_child_env(_EXE_VARIABLE, PYTHONPATH=_SRC),
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "None"
