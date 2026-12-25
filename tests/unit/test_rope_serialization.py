"""One rope operation at a time per workspace, and ``close()`` never runs under one (ADR 0016).

Each test holds the backend's worker on a gate inside a rope call, so the order of
what follows is fixed by the test rather than by thread timing.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from rope.base.project import Project  # type: ignore[import-untyped]

from python_refactor_mcp.backends import rope_backend as rope_backend_module
from python_refactor_mcp.backends.rope_backend import RopeBackend
from python_refactor_mcp.errors import RopeError, ToolInputError
from python_refactor_mcp.models import SignatureOperation, TextEdit
from python_refactor_mcp.tools import refactoring
from python_refactor_mcp.tools.refactoring import signature as signature_module
from tests.helpers import make_config

_SOURCE = "X = 1\n\n\ndef f(a, b):\n    return b\n\n\nf(1, b=2)\n"


class _Gate:
    """Stands in for rope's ``find_errors`` and holds the first call until opened."""

    def __init__(self) -> None:
        self.open = threading.Event()
        self.entered = threading.Event()
        self.entered_again = threading.Event()
        self.events: list[str] = []
        self._calls = 0

    def __call__(self, project: object, resource: object) -> list[object]:
        _ = (project, resource)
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


async def _until(predicate: Callable[[], bool]) -> None:
    """Yield to the loop until *predicate* holds; a wall-clock guard turns a hang into a failure."""
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline, "condition never held"
        await asyncio.sleep(0.001)


async def _submitted() -> None:
    """Let just-created tasks run up to their worker dispatch."""
    for _ in range(10):
        await asyncio.sleep(0)


def _backend(tmp_path: Path) -> tuple[RopeBackend, str]:
    module = tmp_path / "m.py"
    module.write_text(_SOURCE, encoding="utf-8")
    backend = RopeBackend(make_config(tmp_path))
    backend.initialize()
    return backend, str(module)


def _start_before_timeout(
    monkeypatch: pytest.MonkeyPatch, backend: RopeBackend, entered: threading.Event
) -> None:
    """Hold dispatch until the worker is inside the call, so no timeout can expire while it is queued.

    The caller's timeout starts only after ``submit`` returns. Undo ``monkeypatch`` after
    the first dispatch.
    """
    submit = backend._executor.submit

    def submit_and_wait(*args: Any) -> Any:
        future = submit(*args)
        assert entered.wait(10)
        return future

    monkeypatch.setattr(backend._executor, "submit", submit_and_wait)


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> _Gate:
    held = _Gate()
    monkeypatch.setattr(rope_backend_module, "_rope_find_errors", held)
    return held


@pytest.fixture
def closes(monkeypatch: pytest.MonkeyPatch, gate: _Gate) -> list[tuple[str, ...]]:
    """Record, for each ``Project.close``, what the gated call had done by then."""
    seen: list[tuple[str, ...]] = []
    original = Project.close

    def close(project: Project) -> None:
        seen.append(tuple(gate.events))
        original(project)

    monkeypatch.setattr(Project, "close", close)
    return seen


@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_next_call_waits_for_an_abandoned_worker(
    tmp_path: Path, gate: _Gate, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Guards: a caller that left does not free the project for the next call."""
    backend, module = _backend(tmp_path)
    try:
        backend._timeout = 0.05 if how == "timeout" else 30.0
        with monkeypatch.context() as patch:
            _start_before_timeout(patch, backend, gate.entered)
            first = asyncio.ensure_future(backend.find_errors(module))
            await _until(gate.entered.is_set)
        if how == "cancel":
            first.cancel()
        with pytest.raises(asyncio.CancelledError if how == "cancel" else RopeError):
            await first
        backend._timeout = 30.0
        second = asyncio.ensure_future(backend.find_errors(module))

        assert not await asyncio.to_thread(gate.entered_again.wait, 0.5)
    finally:
        gate.open.set()
    assert await second == []
    assert gate.events == ["enter1", "exit1", "enter2", "exit2"]
    backend.close()


async def test_a_write_that_times_out_in_the_queue_is_never_applied(tmp_path: Path, gate: _Gate) -> None:
    """Guards: queue wait counts against the timeout, and an expired queued write is skipped."""
    backend, module = _backend(tmp_path)
    try:
        first = asyncio.ensure_future(backend.find_errors(module))
        await _until(gate.entered.is_set)
        backend._timeout = 0.05
        with pytest.raises(RopeError, match="rope.rename failed"):
            await backend.rename(module, 0, 0, "Y", apply=True)
    finally:
        gate.open.set()
    await first
    backend._timeout = 30.0
    await backend.get_history()  # FIFO: everything queued before this has been handled

    assert Path(module).read_text(encoding="utf-8") == _SOURCE
    backend.close()


async def test_close_waits_behind_the_running_call_and_refuses_the_rest(
    tmp_path: Path, gate: _Gate, closes: list[tuple[str, ...]]
) -> None:
    """Guards: close never runs under a worker, returns at once, and is safe to repeat."""
    backend, module = _backend(tmp_path)
    try:
        running = asyncio.ensure_future(backend.find_errors(module))
        await _until(gate.entered.is_set)
        queued = asyncio.ensure_future(backend.find_errors(module))
        await _submitted()

        backend.close()
        backend.close()

        assert closes == []
        assert backend.is_ready is False
    finally:
        gate.open.set()
    assert await running == []
    with pytest.raises(RopeError, match="not initialized"):
        await queued
    await _until(lambda: bool(closes))

    assert closes == [("enter1", "exit1")]


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda backend, module: backend.find_errors(module), id="find_errors"),
        pytest.param(lambda backend, module: backend.undo(), id="undo"),
        pytest.param(lambda backend, module: backend.get_history(), id="history"),
        pytest.param(lambda backend, module: backend.begin_change_stack(), id="begin_stack"),
        pytest.param(lambda backend, module: backend.commit_change_stack(), id="commit_stack"),
    ],
)
async def test_calls_after_close_are_refused(
    tmp_path: Path, call: Callable[[RopeBackend, str], Awaitable[object]]
) -> None:
    """Guards: a closed backend answers with its own error, not an executor failure."""
    backend, module = _backend(tmp_path)
    backend.close()

    with pytest.raises(RopeError, match=r"^rope backend is not initialized\.$"):
        await call(backend, module)


async def test_a_failing_close_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Guards: the deferred close cannot fail silently once ``close()`` has returned."""
    backend, _module = _backend(tmp_path)

    def broken(project: Project) -> None:
        _ = project
        raise OSError("history locked")

    monkeypatch.setattr(Project, "close", broken)
    with caplog.at_level(logging.WARNING, logger=rope_backend_module.__name__):
        backend.close()
        await _until(lambda: any("Rope close failed" in r.getMessage() for r in caplog.records))

    record = next(r for r in caplog.records if "Rope close failed" in r.getMessage())
    assert record.exc_info is not None and str(record.exc_info[1]) == "history locked"


async def test_queued_commits_commit_the_stack_once(tmp_path: Path, gate: _Gate) -> None:
    """Guards: a queued stack operation reads the stack when it runs, not when it was requested."""
    backend, module = _backend(tmp_path)
    await backend.begin_change_stack()
    await backend.rename(module, 0, 0, "Y", apply=True)
    try:
        blocker = asyncio.ensure_future(backend.find_errors(module))
        await _until(gate.entered.is_set)
        first = asyncio.ensure_future(backend.commit_change_stack())
        second = asyncio.ensure_future(backend.commit_change_stack())
        await _submitted()
    finally:
        gate.open.set()
    await blocker

    assert (await first).applied is True
    with pytest.raises(ToolInputError, match="no active change stack"):
        await second
    assert Path(module).read_text(encoding="utf-8").startswith("Y = 1\n")
    backend.close()


async def test_change_signature_preview_and_apply_are_one_operation(
    tmp_path: Path, gate: _Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards: no other write lands between the signature preview and its full-file apply."""
    backend, module = _backend(tmp_path)
    pyright = AsyncMock()
    pyright.prepare_rename.return_value = {"placeholder": "f"}
    pyright.get_diagnostics.return_value = []
    renamed = threading.Event()
    restore = signature_module.restore_signature_metadata

    def slow_restore(*args: object) -> str:
        renamed.wait(0.5)  # the gap a concurrent write would need
        return restore(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(signature_module, "restore_signature_metadata", slow_restore)
    # One default worker keeps the submission order for callers of the loop's own pool too.
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
    try:
        blocker = asyncio.ensure_future(backend.find_errors(module))
        await _until(gate.entered.is_set)
        operations = [SignatureOperation(op="rename", index=1, new_name="z")]
        change = asyncio.ensure_future(
            refactoring.change_signature(pyright, backend, module, 3, 4, operations, apply=True)
        )
        await _submitted()
        rename = asyncio.ensure_future(backend.rename(module, 0, 0, "Y", apply=True))
        rename.add_done_callback(lambda _done: renamed.set())
        await _submitted()
    finally:
        gate.open.set()
    await asyncio.gather(blocker, change, rename)

    content = Path(module).read_text(encoding="utf-8")
    assert content.startswith("Y = 1\n")
    assert "def f(a, z):\n    return z\n" in content
    backend.close()


@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_signature_change_abandoned_while_planning_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Guards: a caller told its change_signature failed never finds it applied afterwards."""
    backend, module = _backend(tmp_path)
    planning, release = threading.Event(), threading.Event()

    def held(edits: list[TextEdit]) -> list[TextEdit]:
        planning.set()
        release.wait(10)
        return edits

    operations = [SignatureOperation(op="rename", index=1, new_name="z")]
    try:
        backend._timeout = 0.05 if how == "timeout" else 30.0
        with monkeypatch.context() as patch:
            _start_before_timeout(patch, backend, planning)
            change = asyncio.ensure_future(
                backend.change_signature(module, 3, 4, operations, apply=True, correct_edits=held)
            )
            await _until(planning.is_set)
        if how == "cancel":
            change.cancel()
        with pytest.raises(asyncio.CancelledError if how == "cancel" else RopeError):
            await change
    finally:
        release.set()
    backend._timeout = 30.0
    await backend.get_history()  # FIFO: the abandoned operation has finished

    assert Path(module).read_text(encoding="utf-8") == _SOURCE
    backend.close()


def test_project_closes_after_the_worker_when_the_loop_and_process_exit(tmp_path: Path) -> None:
    """Guards: a close deferred behind a worker still runs once the event loop is gone."""
    (tmp_path / "m.py").write_text(_SOURCE, encoding="utf-8")
    script = textwrap.dedent(
        """
        import asyncio, sys, threading
        from pathlib import Path
        from rope.base.project import Project
        from python_refactor_mcp.backends import rope_backend
        from tests.helpers import make_config

        entered, gate = threading.Event(), threading.Event()

        def held(project, resource):
            entered.set()
            gate.wait(10)
            print("worker returned", flush=True)
            return []

        original = Project.close

        def close(project):
            print("project closed", flush=True)
            original(project)

        rope_backend._rope_find_errors = held
        Project.close = close

        async def main(root):
            backend = rope_backend.RopeBackend(make_config(root))
            backend.initialize()
            call = asyncio.ensure_future(backend.find_errors(str(root / "m.py")))
            while not entered.is_set():
                await asyncio.sleep(0.001)
            call.cancel()
            backend.close()
            threading.Timer(0.5, gate.set).start()

        asyncio.run(main(Path(sys.argv[1])))
        """
    )

    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=Path(__file__).resolve().parents[2],
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == ["worker returned", "project closed"]
