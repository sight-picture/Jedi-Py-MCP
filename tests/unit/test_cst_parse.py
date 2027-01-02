"""LibCST's native parser kills the process on deep source; the guarded entry point must not."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading
from pathlib import Path

import libcst as cst
import pytest

from python_refactor_mcp.errors import ParseProbeError, SourceTooDeepError, ToolInputError
from python_refactor_mcp.util import cst_parse

_DEPTH = 20_000
_DEEP_EXPRESSION = "(a + " * _DEPTH + "a" + ")" * _DEPTH

_CRASH_SHAPES = {
    "parens": "x = " + _DEEP_EXPRESSION + "\n",
    "call": "x = a" + "()" * _DEPTH + "\n",
    "attribute": "x = a" + ".b" * _DEPTH + "\n",
    "power": "x = " + "**".join(["a"] * _DEPTH) + "\n",
    "comprehension": "x = [0" + " for a,b in c" * 2_500 + "]\n",
    "elif": "if a:\n    pass\n" + "elif a:\n    pass\n" * _DEPTH,
    "lambda": "x = " + "lambda a,b: " * _DEPTH + "0\n",
    "nested_call": "x = " + "f(a + " * 2_000 + "a" + ")" * 2_000 + "\n",
}

# Run in a child interpreter: on unguarded code the parse takes the whole process down.
_SEARCH_SCRIPT = """
import asyncio, json, sys
from pathlib import Path
from python_refactor_mcp.tools import search
from tests.helpers import make_config

results, scanned, failures = asyncio.run(
    search.structural_search(make_config(Path(sys.argv[1])), "m.Call(func=m.Name('print'))")
)
print(json.dumps([len(results), scanned, [[Path(f.file_path).name, f.error_type] for f in failures]]))
"""

_REPLACE_SCRIPT = """
import asyncio, sys
from unittest.mock import AsyncMock
from python_refactor_mcp.errors import SourceTooDeepError
from python_refactor_mcp.tools.search.structural import structural_replace

replacement = sys.stdin.read()
try:
    asyncio.run(structural_replace(AsyncMock(), "m.Name('a')", replacement, file_path=sys.argv[1]))
except SourceTooDeepError as exc:
    print(exc)
"""


def _run_child(script: str, argument: Path, stdin: str | None) -> str:
    completed = subprocess.run(
        [sys.executable, "-c", script, str(argument)],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=Path(__file__).parents[2],
        check=False,
    )
    assert completed.returncode == 0, f"child exit {completed.returncode:#x}: {completed.stderr[-2000:]}"
    return completed.stdout.strip()


@pytest.mark.parametrize("shape", sorted(_CRASH_SHAPES))
def test_structural_search_survives_a_file_that_crashes_the_parser(shape: str, tmp_path: Path) -> None:
    """A parser-crashing file is one scan failure; the process and the other files survive."""
    (tmp_path / "good.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "deep.py").write_text(_CRASH_SHAPES[shape], encoding="utf-8")

    found, scanned, failures = json.loads(_run_child(_SEARCH_SCRIPT, tmp_path, None))

    assert (found, scanned, failures) == (1, 1, [["deep.py", "SourceTooDeepError"]])


def test_structural_replace_rejects_a_replacement_that_crashes_the_parser(tmp_path: Path) -> None:
    """Caller-supplied expression text is guarded like a file."""
    target = tmp_path / "target.py"
    target.write_text("x = a\n", encoding="utf-8")

    assert "too deeply nested" in _run_child(_REPLACE_SCRIPT, target, _DEEP_EXPRESSION)


def test_deep_source_is_reported_as_invalid_input_naming_the_subject() -> None:
    with pytest.raises(SourceTooDeepError, match="deep.py") as raised:
        cst_parse.parse_module(_CRASH_SHAPES["parens"], "deep.py")

    assert isinstance(raised.value, ToolInputError)
    assert not isinstance(raised.value, cst.ParserSyntaxError)


@pytest.mark.parametrize(
    "source",
    ["x = " + "(" * 190 + "a" + ")" * 190 + "\n", "x = [" + "1, " * 10_000 + "]\n"],
    ids=["nested", "wide"],
)
def test_legitimate_source_parses_from_a_deep_call_stack(source: str) -> None:
    """Valid source is not refused, however much stack the caller has already used."""

    def descend(levels: int) -> cst.Module:
        return descend(levels - 1) if levels else cst_parse.parse_module(source, "file.py")

    assert descend(500).code == source


@pytest.mark.parametrize("source", ["x = (\n", "x = (\n" + "# pad\n" * 100], ids=["short", "probed"])
def test_syntax_errors_keep_their_libcst_type(source: str) -> None:
    with pytest.raises(cst.ParserSyntaxError):
        cst_parse.parse_module(source, "file.py")


def test_parse_stack_is_at_least_twice_the_probe_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    """What the helper survives cannot overflow the parent, on any platform default."""
    assert cst_parse.PARSE_STACK >= 2 * cst_parse.PROBE_STACK
    sizes: list[int] = []
    original = threading.stack_size

    def record(*size: int) -> int:
        sizes.extend(size)
        return original(*size)

    monkeypatch.setattr(threading, "stack_size", record)
    before = original()

    cst_parse.parse_module("x = 1\n", "file.py")

    assert sizes == [cst_parse.PARSE_STACK, before]
    assert original() == before


@pytest.mark.parametrize(
    "shape",
    [
        lambda n: "(" * n + "a" + ")" * n,
        lambda n: "a" + "()" * n,
        lambda n: "lambda: " * n + "0",
        lambda n: "-" * n + "a",
    ],
    ids=["parens", "call", "lambda", "unary"],
)
def test_sources_that_skip_the_probe_cannot_crash(shape) -> None:  # type: ignore[no-untyped-def]
    depth = 1
    while len(shape(depth + 1)) < cst_parse.PROBE_SKIP_CHARS:
        depth += 1

    cst_parse.parse_expression(shape(depth), "value")


def _stub(body: str) -> list[str]:
    preamble = "import sys, os, ctypes, time\nsys.stdout.buffer.write(b'ready\\n'); sys.stdout.flush()\n"
    return [sys.executable, "-c", preamble + "sys.stdin.buffer.readline()\n" + body]


@pytest.mark.skipif(sys.platform != "win32", reason="NTSTATUS exit codes")
@pytest.mark.parametrize("code", [0xC00000FD, 0x80000001, 0xC0000005])
def test_a_stack_crash_of_the_helper_means_too_deep(code: int) -> None:
    probe = cst_parse.ParseProbe(_stub(f"ctypes.windll.kernel32.ExitProcess(ctypes.c_uint({code}))\n"))

    with pytest.raises(SourceTooDeepError, match="crashed"):
        probe.check("module", "x" * 1_000_000, "file.py")


@pytest.mark.parametrize("name", ["SIGSEGV", "SIGBUS"])
def test_fatal_signals_count_as_stack_crashes(name: str) -> None:
    number = getattr(signal, name, None)
    if number is None:
        pytest.skip(f"{name} does not exist here")

    assert -int(number) in cst_parse._STACK_CRASH_CODES


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (_stub("os._exit(3)\n"), "exited with code 3"),
        ([sys.executable, "-c", "raise SystemExit(4)"], "did not start"),
        (["no-such-parse-helper"], "Cannot start"),
    ],
    ids=["dies", "never_ready", "cannot_spawn"],
)
def test_other_helper_failures_do_not_blame_the_source(command: list[str], expected: str) -> None:
    probe = cst_parse.ParseProbe(command)

    with pytest.raises(ParseProbeError, match=expected):
        probe.check("module", "x = 1\n", "file.py")
    probe.close()


def test_a_helper_that_does_not_finish_is_killed() -> None:
    probe = cst_parse.ParseProbe(_stub("time.sleep(600)\n"), timeout_for=lambda _length: 1.0)

    with pytest.raises(SourceTooDeepError, match="did not finish"):
        probe.check("module", "x = 1\n", "file.py")


def test_a_dead_helper_is_replaced() -> None:
    probe = cst_parse.ParseProbe()
    with pytest.raises(SourceTooDeepError):
        probe.check("module", _CRASH_SHAPES["parens"], "file.py")

    probe.check("module", "x = 1\n", "file.py")
    helper = probe._process
    assert helper is not None

    probe.close()

    assert helper.poll() is not None


def test_the_packaged_executable_flag_starts_the_helper() -> None:
    probe = cst_parse.ParseProbe([sys.executable, "-m", "python_refactor_mcp", cst_parse.FROZEN_PROBE_FLAG])

    probe.check("module", "x = 1\n", "file.py")

    probe.close()
