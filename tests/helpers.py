"""Shared test helper factories for unit tests."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Executor
from pathlib import Path
from typing import Any

import pytest

from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.models import Diagnostic, Location, Position, Range, TextEdit


def many_from(
    per_file: Callable[[str], Awaitable[list[Diagnostic]]],
) -> Callable[..., Awaitable[list[Any]]]:
    """Adapt a per-file coroutine to the backend's ``get_diagnostics_many`` result shape."""

    async def many(
        paths: list[str], *, concurrency: int = 1, stop_on_error: bool = False, close_opened: bool = False
    ) -> list[list[Diagnostic] | Exception]:
        results: list[list[Diagnostic] | Exception] = []
        for path in paths:
            try:
                results.append(await per_file(path))
            except Exception as exc:
                results.append(exc)
                if stop_on_error:
                    break
        return results

    return many


def many_returning(result: list[Diagnostic] | Exception) -> Callable[..., Awaitable[list[Any]]]:
    """A ``get_diagnostics_many`` stand-in giving every file the same diagnostics or failure."""

    async def per_file(_path: str) -> list[Diagnostic]:
        if isinstance(result, Exception):
            raise result
        return result

    return many_from(per_file)


def make_location(path: str, line: int, character: int) -> Location:
    return Location(
        file_path=path,
        range=Range(
            start=Position(line=line, character=character),
            end=Position(line=line, character=character + 1),
        ),
    )


def make_edit(path: str) -> TextEdit:
    return TextEdit(
        file_path=path,
        range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
        new_text="x",
    )


def make_diag(path: str, line: int) -> Diagnostic:
    return Diagnostic(
        file_path=path,
        range=Range(start=Position(line=line, character=0), end=Position(line=line, character=1)),
        severity="error",
        message=f"e{line}",
        code=None,
    )


def make_config(tmp_path: Path) -> ServerConfig:
    return ServerConfig(
        workspace_root=tmp_path,
        python_executable=tmp_path / ".venv" / "Scripts" / "python.exe",
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )


class Gate:
    """Stands in for a library call and holds the first one until opened."""

    def __init__(self) -> None:
        self.open = threading.Event()
        self.entered = threading.Event()
        self.entered_again = threading.Event()
        self.events: list[str] = []
        self._calls = 0

    def __call__(self, *args: object, **kwargs: object) -> list[object]:
        _ = (args, kwargs)
        self._calls += 1
        number = self._calls
        self.events.append(f"enter{number}")
        if number == 1:
            self.entered.set()
            self.open.wait(10)
        else:
            self.entered_again.set()
        self.events.append(f"exit{number}")
        return []


async def until(predicate: Callable[[], bool]) -> None:
    """Yield to the loop until *predicate* holds; a wall-clock guard turns a hang into a failure."""
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline, "condition never held"
        await asyncio.sleep(0.001)


def start_before_timeout(monkeypatch: pytest.MonkeyPatch, executor: Executor, entered: threading.Event) -> None:
    """Hold dispatch until the worker is inside the call, so no timeout can expire while it is queued.

    The caller's timeout starts only after ``submit`` returns. Undo ``monkeypatch`` after
    the first dispatch.
    """
    submit = executor.submit

    def submit_and_wait(*args: Any) -> Any:
        future = submit(*args)
        assert entered.wait(10)
        return future

    monkeypatch.setattr(executor, "submit", submit_and_wait)
