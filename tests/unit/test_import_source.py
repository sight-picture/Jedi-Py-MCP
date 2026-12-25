"""A test run uses the source tree under test, whatever the interpreter has installed."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

_CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"
_PROBE = """
import subprocess
import sys
from pathlib import Path

import python_refactor_mcp


def test_source():
    src = Path(__file__).resolve().parents[1] / "src"
    child = subprocess.run(
        [sys.executable, "-c", "import python_refactor_mcp; print(python_refactor_mcp.__file__)"],
        capture_output=True, text=True, check=True,
    )
    for imported in (python_refactor_mcp.__file__, child.stdout.strip()):
        assert Path(imported).resolve().is_relative_to(src), imported
"""


def test_a_test_run_imports_its_own_tree_in_process_and_in_subprocesses(tmp_path: Path) -> None:
    """Guards: a worktree's tests never exercise another checkout's package."""
    (tmp_path / "src" / "python_refactor_mcp").mkdir(parents=True)
    (tmp_path / "src" / "python_refactor_mcp" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    shutil.copyfile(_CONFTEST, tmp_path / "tests" / "conftest.py")
    (tmp_path / "tests" / "test_probe.py").write_text(_PROBE, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}

    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(tmp_path), "tests"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60, check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
