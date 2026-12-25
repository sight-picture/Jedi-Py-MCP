"""The only entry point to LibCST's native parser, which can kill the process.

The parser recurses on the calling thread with no depth limit, so deeply nested source
overflows the stack: the process dies and no ``except`` runs. No cheap rule over the
source predicts it, so a helper process parses first:

* The helper (``python -m python_refactor_mcp.util.cst_parse``) parses on a
  :data:`PROBE_STACK` thread. If it dies, the source is rejected.
* This process then parses on a :data:`PARSE_STACK` thread. It is twice the helper's,
  so what the helper survived cannot overflow here.

Both sizes are explicit: a default thread stack differs by platform and ``ulimit``.
One helper serves the process. It starts on first use, is replaced after it dies and
exits when its stdin closes.
"""

from __future__ import annotations

import atexit
import contextlib
import signal
import subprocess
import sys
import threading
from collections.abc import Callable

import libcst as cst

from python_refactor_mcp.errors import ParseProbeError, SourceTooDeepError

PROBE_STACK = 4 * 1024 * 1024
PARSE_STACK = 2 * PROBE_STACK

# Source shorter than this cannot nest deeply enough to overflow, so it skips the helper.
PROBE_SKIP_CHARS = 256

FROZEN_PROBE_FLAG = "--parse-probe"

_READY = b"ready\n"
_PARSED = b"ok\n"
_DEEP = b"deep\n"
_MODULE_KIND = "module"
_EXPRESSION_KIND = "expression"
_STARTUP_TIMEOUT_SECONDS = 60.0

# Windows: stack overflow, guard page violation, access violation. POSIX: a fatal signal.
_STACK_CRASH_CODES = frozenset(
    {0xC00000FD, 0x80000001, 0xC0000005}
    | {-int(number) for name in ("SIGSEGV", "SIGBUS") if (number := getattr(signal, name, None)) is not None}
)

# ``threading.stack_size`` is process-wide, so set-start-restore runs one at a time.
_stack_lock = threading.Lock()


def _parse(kind: str, source: str) -> object:
    if kind == _EXPRESSION_KIND:
        return cst.parse_expression(source)
    return cst.parse_module(source)


def _start_with_stack(target: Callable[[], None], stack_size: int) -> threading.Thread:
    with _stack_lock:
        previous = threading.stack_size(stack_size)
        try:
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
        finally:
            threading.stack_size(previous)
    return thread


def _on_parse_stack[T](work: Callable[[], T]) -> T:
    """Run *work* on a :data:`PARSE_STACK` thread and return or raise its outcome."""
    results: list[T] = []
    failures: list[BaseException] = []

    def run() -> None:
        try:
            results.append(work())
        except BaseException as exc:
            failures.append(exc)

    _start_with_stack(run, PARSE_STACK).join()
    if failures:
        raise failures[0]
    return results[0]


def _probe_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, FROZEN_PROBE_FLAG]
    # -P keeps the server's working directory, possibly a workspace, off ``sys.path``.
    return [sys.executable, "-P", "-m", "python_refactor_mcp.util.cst_parse"]


def _timeout_for(length: int) -> float:
    """Seconds allowed for one probe: several times the slowest measured parse rate."""
    return 60.0 + 60.0 * length / 1_000_000


class ParseProbe:
    """Client of the helper process that parses a source before this process does."""

    def __init__(
        self,
        command: list[str] | None = None,
        timeout_for: Callable[[int], float] = _timeout_for,
    ) -> None:
        self._command = command
        self._timeout_for = timeout_for
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None

    def check(self, kind: str, source: str, subject: str) -> None:
        """Return if the helper survives parsing *source*; a syntax error counts as surviving.

        Raises ``SourceTooDeepError`` naming *subject* when the parser crashes, recurses
        too deeply or does not finish, and ``ParseProbeError`` when the helper fails in
        any other way.
        """
        data = source.encode("utf-8", "surrogatepass")
        with self._lock:
            process = self._running()
            timed_out = threading.Event()
            timer = self._deadline(process, self._timeout_for(len(data)), timed_out)
            try:
                reply = self._exchange(process, f"{kind} {len(data)}\n".encode() + data)
            finally:
                timer.cancel()
            if reply == _PARSED:
                return
            if reply == _DEEP:
                raise SourceTooDeepError(f"{subject} is too deeply nested to parse")
            returncode = self._discard()
        if timed_out.is_set():
            raise SourceTooDeepError(f"{subject} is too deeply nested or too large: parsing did not finish")
        if returncode in _STACK_CRASH_CODES:
            raise SourceTooDeepError(f"{subject} is too deeply nested to parse: the parser crashed")
        raise ParseProbeError(f"Parse helper exited with code {returncode}")

    def close(self) -> None:
        """Stop the helper, if one is running."""
        with self._lock:
            if self._process is not None:
                self._discard()

    def _running(self) -> subprocess.Popen[bytes]:
        if self._process is not None:
            if self._process.poll() is None:
                return self._process
            self._discard()
        try:
            process = subprocess.Popen(
                self._command if self._command is not None else _probe_command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise ParseProbeError(f"Cannot start the parse helper: {exc}") from exc
        self._process = process
        timer = self._deadline(process, _STARTUP_TIMEOUT_SECONDS, threading.Event())
        try:
            assert process.stdout is not None
            ready = process.stdout.readline()
        finally:
            timer.cancel()
        if ready != _READY:
            returncode = self._discard()
            raise ParseProbeError(f"Parse helper did not start (exit code {returncode})")
        return process

    @staticmethod
    def _deadline(process: subprocess.Popen[bytes], seconds: float, expired: threading.Event) -> threading.Timer:
        """Kill *process* after *seconds*, which ends a blocked pipe read or write."""

        def expire() -> None:
            expired.set()
            process.kill()

        timer = threading.Timer(seconds, expire)
        timer.daemon = True
        timer.start()
        return timer

    @staticmethod
    def _exchange(process: subprocess.Popen[bytes], request: bytes) -> bytes:
        assert process.stdin is not None and process.stdout is not None
        try:
            process.stdin.write(request)
            process.stdin.flush()
        except OSError:
            pass  # The helper died mid-request; its exit code says why.
        return process.stdout.readline()

    def _discard(self) -> int:
        """Reap the current helper and return its exit code."""
        process = self._process
        assert process is not None and process.stdin is not None and process.stdout is not None
        self._process = None
        with contextlib.suppress(OSError):  # unsent bytes to a dead helper
            process.stdin.close()
        try:
            returncode = process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            returncode = process.wait()
        process.stdout.close()
        return returncode


_probe = ParseProbe()
atexit.register(_probe.close)


def _guarded_parse(kind: str, source: str, subject: str) -> object:
    if len(source) >= PROBE_SKIP_CHARS:
        _probe.check(kind, source, subject)
    return _on_parse_stack(lambda: _parse(kind, source))


def parse_module(source: str, subject: str) -> cst.Module:
    """``libcst.parse_module`` that rejects, rather than dies on, too-deep source.

    *subject* names the input in ``SourceTooDeepError``. Raises LibCST's
    ``ParserSyntaxError`` as the native function does.
    """
    module = _guarded_parse(_MODULE_KIND, source, subject)
    assert isinstance(module, cst.Module)
    return module


def parse_expression(source: str, subject: str) -> cst.BaseExpression:
    """``libcst.parse_expression`` under the same guard as :func:`parse_module`."""
    expression = _guarded_parse(_EXPRESSION_KIND, source, subject)
    assert isinstance(expression, cst.BaseExpression)
    return expression


def _serve_requests() -> None:
    requests, replies = sys.stdin.buffer, sys.stdout.buffer
    replies.write(_READY)
    replies.flush()
    while header := requests.readline():
        kind, length = header.split()
        source = requests.read(int(length)).decode("utf-8", "surrogatepass")
        reply = _PARSED
        try:
            _parse(kind.decode(), source)
        except RecursionError, MemoryError:
            reply = _DEEP
        except BaseException:
            pass  # The parent's own parse raises this for its caller.
        replies.write(reply)
        replies.flush()


def serve() -> None:
    """Run the helper side until stdin closes."""
    _start_with_stack(_serve_requests, PROBE_STACK).join()


if __name__ == "__main__":
    serve()
