"""Shared pytest fixtures for unit and integration tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

collect_ignore_glob = ["integration/fixtures/**"]

# The interpreter's installed package may belong to another checkout (git worktrees).
# Put the tree under test first, for this process and for every process a test starts.
_SRC = str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, _SRC)
os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, (_SRC, os.environ.get("PYTHONPATH"))))


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> Path:
    """Create a temporary workspace with a sample Python source file."""
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    sample_file = src_dir / "sample.py"
    sample_file.write_text(
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def sample_python_file(tmp_workspace: Path) -> Path:
    """Return the path to the sample Python source file."""
    return tmp_workspace / "src" / "sample.py"
