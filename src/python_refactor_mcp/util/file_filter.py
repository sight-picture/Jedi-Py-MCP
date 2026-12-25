"""Filtered file iteration with sensible directory exclusions."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from python_refactor_mcp.errors import BackendError
from python_refactor_mcp.models import ScanFailure

DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        ".venv",
        "venv",
        "__pycache__",
        ".git",
        "node_modules",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".eggs",
    }
)


@dataclass(frozen=True, slots=True)
class FileScan:
    """Files found during a workspace walk and the entries it could not inspect."""

    files: list[Path]
    failures: list[ScanFailure]

    def require_complete(self, error_cls: type[BackendError]) -> list[Path]:
        """Reject partial discovery when the caller requires a complete file set."""
        if self.failures:
            error_types = ", ".join(failure.error_type for failure in self.failures[:3])
            raise error_cls(f"Could not enumerate {len(self.failures)} scan path(s): {error_types}.")
        return self.files


def scan_path_kind(path: Path) -> int | None:
    """Return the stat file type, or None if the path cannot name an existing entry."""
    try:
        return stat.S_IFMT(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None
    except OSError as error:
        if getattr(error, "winerror", None) == 123:  # ERROR_INVALID_NAME
            return None
        raise


def python_files(
    root: Path,
    exclude_dirs: set[str] | None = None,
) -> FileScan:
    """Find Python files and enumeration failures below *root* in stable order.

    Prune excluded subtrees before descent, using ``DEFAULT_EXCLUDE_DIRS``
    when *exclude_dirs* is ``None``.
    """
    effective = exclude_dirs if exclude_dirs is not None else DEFAULT_EXCLUDE_DIRS
    return scan_files(root, ".py", effective)


def scan_files(root: Path, suffix: str, exclude_dirs: set[str] | frozenset[str]) -> FileScan:
    """Find files ending in *suffix* and enumeration failures below *root* in stable order."""
    results: list[Path] = []
    failures: list[ScanFailure] = []

    def record_error(path: Path, error: OSError) -> None:
        failures.append(ScanFailure(file_path=str(path), phase="enumerate", error_type=type(error).__name__))

    pending = [root]
    while pending:
        directory = pending.pop()
        children: list[Path] = []
        try:
            # The caller can select a linked root. For queued children, recheck
            # for symlinks at descent because the entry may have changed.
            if directory != root and stat.S_ISLNK(directory.lstat().st_mode):
                continue
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = directory / entry.name
                    try:
                        if entry.is_dir():
                            if entry.name not in exclude_dirs:
                                children.append(path)
                        elif entry.name.endswith(suffix) and scan_path_kind(path) == stat.S_IFREG:
                            results.append(path)
                    except OSError as error:
                        record_error(path, error)
        except OSError as error:
            record_error(directory, error)
        pending.extend(reversed(children))
    return FileScan(
        files=sorted(results),
        failures=sorted(failures, key=lambda failure: (failure.file_path, failure.error_type)),
    )


TEST_DIRECTORY_NAMES: frozenset[str] = frozenset({"tests", "test"})


def resolve_test_filter_root(root: Path) -> Path | None:
    """Resolve the test-filter root once for a scan, falling back to filename-only checks."""
    try:
        return root.resolve()
    except (ValueError, OSError):
        return None


def is_test_file(path: Path, *, resolved_root: Path | None) -> bool:
    """Return whether *path* is a test module.

    A module is a test file when its name is ``test_*``, ``*_test.py`` or
    ``conftest.py``, or when any directory between *resolved_root* and the file
    is named ``tests`` or ``test`` (compared with ``os.path.normcase``, so
    case-insensitive on Windows only). Only components below *resolved_root*
    count. The filename rule applies on its own when *resolved_root* is
    ``None``, when *path* resolves outside it, or when *path* cannot be resolved.
    """
    name = path.name
    if name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py":
        return True
    if resolved_root is None:
        return False
    try:
        relative_parent = path.resolve().relative_to(resolved_root).parent
    except (ValueError, OSError):
        return False
    return any(os.path.normcase(part) in TEST_DIRECTORY_NAMES for part in relative_parent.parts)
