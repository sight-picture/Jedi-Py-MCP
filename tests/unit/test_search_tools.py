"""Unit tests for search tool orchestration and fallbacks."""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from unittest.mock import AsyncMock, call, patch

import pytest

from python_refactor_mcp.errors import PyrightError, ToolInputError
from python_refactor_mcp.models import Diagnostic, ImportSuggestion, Location, Position, Range, SymbolInfo
from python_refactor_mcp.tools import search
from python_refactor_mcp.tools.search._helpers import resolve_target_files
from python_refactor_mcp.util.file_filter import is_test_file, resolve_test_filter_root
from tests.helpers import make_config as _config
from tests.helpers import many_returning


def _location(path: Path, line: int, character: int) -> Location:
    return Location(
        file_path=str(path.resolve()),
        range=Range(
            start=Position(line=line, character=character),
            end=Position(line=line, character=character + 1),
        ),
    )


@pytest.mark.asyncio
async def test_find_constructors_filters_for_call_sites(tmp_path: Path) -> None:
    """Ensure constructor search returns only real call sites for class usage."""
    source = tmp_path / "sample.py"
    source.write_text(
        "class Widget:\n"
        "    pass\n\n"
        "x = Widget(1, size=2)\n"
        "class Sub(Widget):\n"
        "    pass\n",
        encoding="utf-8",
    )

    pyright = AsyncMock()
    pyright.get_references.return_value = [
        _location(source, 0, 6),
        _location(source, 3, 4),
    ]

    result = await search.find_constructors(pyright, _config(tmp_path), "Widget", str(source))

    assert len(result.items) == 1
    assert result.items[0].class_name == "Widget"
    assert result.items[0].arguments == ["1", "size=2"]
    assert result.scan_failures == []


@pytest.mark.asyncio
async def test_find_constructors_reports_unparseable_files(tmp_path: Path) -> None:
    """An invalid candidate is a visible partial scan, not an empty success."""
    invalid = tmp_path / "invalid.py"
    invalid.write_text("class Widget(:\n", encoding="utf-8")

    result = await search.find_constructors(AsyncMock(), _config(tmp_path), "Widget")

    assert result.items == []
    assert result.files_scanned == 0
    assert len(result.scan_failures) == 1
    assert result.scan_failures[0].file_path == str(invalid.resolve())
    assert result.scan_failures[0].error_type == "SyntaxError"


@pytest.mark.asyncio
async def test_structural_search_returns_matches(tmp_path: Path) -> None:
    """Ensure structural search returns matched snippets and ranges."""
    source = tmp_path / "sample.py"
    source.write_text(
        "def f():\n"
        "    print('a')\n"
        "    print('b')\n",
        encoding="utf-8",
    )

    results, files_scanned, scan_failures = await search.structural_search(
        _config(tmp_path),
        "m.Call(func=m.Name('print'))",
        str(source),
    )

    assert len(results) == 2
    assert all("print" in item.matched_text for item in results)
    assert files_scanned == 1
    assert scan_failures == []


@pytest.mark.asyncio
async def test_structural_search_reports_parse_failures(tmp_path: Path) -> None:
    """Invalid files are visible to callers instead of disappearing from results."""
    (tmp_path / "valid.py").write_text("print('ok')\n", encoding="utf-8")
    invalid = tmp_path / "invalid.py"
    invalid.write_text("def broken(:\n", encoding="utf-8")

    results, files_scanned, scan_failures = await search.structural_search(
        _config(tmp_path), "m.Call(func=m.Name('print'))"
    )

    assert len(results) == 1
    assert files_scanned == 1
    assert len(scan_failures) == 1
    assert scan_failures[0].file_path == str(invalid.resolve())
    assert scan_failures[0].phase == "read_or_parse"


@pytest.mark.asyncio
async def test_structural_search_records_a_too_deep_file_and_scans_the_rest(tmp_path: Path) -> None:
    """A parseable file too deep to visit is that file's failure, not the whole search's."""
    (tmp_path / "valid.py").write_text("print('ok')\n", encoding="utf-8")
    deep = tmp_path / "deep.py"
    deep.write_text("x = " + " + ".join(["1"] * 1000) + "\n", encoding="utf-8")

    results, files_scanned, scan_failures = await search.structural_search(
        _config(tmp_path), "m.Call(func=m.Name('print'))"
    )

    assert len(results) == 1
    assert files_scanned == 1
    assert [(f.file_path, f.error_type) for f in scan_failures] == [(str(deep.resolve()), "RecursionError")]


@pytest.mark.asyncio
async def test_structural_search_bounds_scans_and_drops_queued_ones_when_cancelled(tmp_path: Path) -> None:
    """At most eight files are scanned at once; cancelling the search starts no further scan."""
    for index in range(20):
        (tmp_path / f"module_{index}.py").write_text("x = 1\n", encoding="utf-8")
    release = threading.Event()
    counter_lock = threading.Lock()
    started: list[str] = []
    original = Path.read_text

    def held_read(path: Path, *args: str, **kwargs: str) -> str:
        with counter_lock:
            started.append(path.name)
        assert release.wait(30)
        return original(path, *args, **kwargs)

    with patch.object(Path, "read_text", held_read):
        search_task = asyncio.create_task(search.structural_search(_config(tmp_path), "m.Assert()"))
        for _ in range(100):
            if len(started) >= 8:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)
        in_flight = len(started)
        search_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await search_task
        release.set()
        await asyncio.sleep(0.2)

    assert in_flight == 8
    assert len(started) == 8


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "site", ["open", "constructors", "dead_code", "unused_symbol_sweep", "structural"]
)
async def test_search_scans_propagate_programming_errors(site: str, tmp_path: Path) -> None:
    """A programming error inside a per-item step is raised, not recorded as a scan failure."""
    source = tmp_path / "api.py"
    source.write_text("class Widget:\n    pass\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])
    pyright.get_references.side_effect = TypeError("bug")
    config = _config(tmp_path)

    with pytest.raises(TypeError, match="bug"):
        if site == "open":
            pyright.ensure_file_open.side_effect = TypeError("bug")
            await search.unused_symbol_sweep(pyright, config, str(source))
        elif site == "constructors":
            await search.find_constructors(pyright, config, "Widget", str(source))
        elif site == "dead_code":
            await search.dead_code_detection(pyright, config, str(source))
        elif site == "unused_symbol_sweep":
            await search.unused_symbol_sweep(pyright, config, str(source))
        else:
            with patch("libcst.parse_module", side_effect=TypeError("bug")):
                await search.structural_search(config, "m.Assert()", str(source))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pattern", "language", "parameter"),
    [
        ("m.Call(", "python", "pattern"),
        ("open('x')", "python", "pattern"),
        ("m.Assert()", "rust", "language"),
        ("m.Assert()", "Python", "language"),
        ("m.Assert()", " python ", "language"),
    ],
)
async def test_structural_search_rejects_invalid_input_as_tool_input_error(
    tmp_path: Path, pattern: str, language: str, parameter: str
) -> None:
    """Caller-input errors surface as ToolInputError naming the parameter."""
    with pytest.raises(ToolInputError, match=rf"\(parameter: {parameter}\)"):
        await search.structural_search(_config(tmp_path), pattern, language=language)


def test_resolve_target_files_rejects_file_path_and_file_paths(tmp_path: Path) -> None:
    """Mutually exclusive path parameters are rejected as ToolInputError naming both."""
    with pytest.raises(ToolInputError, match="file_path, file_paths"):
        resolve_target_files("a.py", ["b.py"], None, _config(tmp_path), exclude_test_files=False)


@pytest.mark.asyncio
async def test_dead_code_detection_marks_unreferenced_symbols(tmp_path: Path) -> None:
    """Ensure dead code detection flags symbols with zero references."""
    source = tmp_path / "sample.py"
    source.write_text(
        "def dead_func():\n"
        "    return 1\n\n"
        "class DeadClass:\n"
        "    pass\n",
        encoding="utf-8",
    )

    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])
    pyright.get_references.return_value = []

    result = await search.dead_code_detection(pyright, _config(tmp_path), str(source))

    names = {item.name for item in result.items}
    assert "dead_func" in names
    assert "DeadClass" in names


@pytest.mark.asyncio
async def test_dead_code_detection_keeps_once_referenced_same_file_helper(tmp_path: Path) -> None:
    """A helper called once in its own file is live; an uncalled sibling is still dead.

    ``get_references`` is queried with ``include_declaration=False``, so a single
    same-file reference is a real call site (regression: bl-0001).
    """
    source = tmp_path / "sample.py"
    source.write_text(
        "def _used_once():\n"
        "    return 1\n\n"
        "def _never_called():\n"
        "    return 2\n\n"
        "VALUE = _used_once()\n",
        encoding="utf-8",
    )

    async def _references(path: str, line: int, character: int, include_declaration: bool) -> list[Location]:
        assert include_declaration is False
        if line == 0:
            return [_location(source, 6, 8)]
        return []

    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])
    pyright.get_references.side_effect = _references

    result = await search.dead_code_detection(pyright, _config(tmp_path), str(source))

    names = {item.name for item in result.items}
    assert "_used_once" not in names
    assert "_never_called" in names


@pytest.mark.asyncio
async def test_dead_code_detection_ignores_declaration_self_reference(tmp_path: Path) -> None:
    """A reference located at the declaration itself is not a use of the symbol."""
    source = tmp_path / "sample.py"
    source.write_text("def dead_func():\n    return 1\n", encoding="utf-8")

    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])
    pyright.get_references.return_value = [_location(source, 0, 4)]

    result = await search.dead_code_detection(pyright, _config(tmp_path), str(source))

    assert {item.name for item in result.items} == {"dead_func"}


@pytest.mark.asyncio
async def test_dead_code_detection_reports_diagnostic_failures(tmp_path: Path) -> None:
    source = tmp_path / "sample.py"
    source.write_text("# no symbols\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning(PyrightError("backend unavailable"))

    result = await search.dead_code_detection(pyright, _config(tmp_path), str(source))

    assert len(result.scan_failures) == 1
    assert result.scan_failures[0].file_path == str(source.resolve())
    assert result.scan_failures[0].error_type == "PyrightError"


@pytest.mark.asyncio
async def test_suggest_imports_uses_jedi_fallback(tmp_path: Path) -> None:
    """Ensure suggest_imports falls back to Jedi when Pyright code actions are empty."""
    source = tmp_path / "sample.py"
    source.write_text("value = OrderedDict()\n", encoding="utf-8")

    pyright = AsyncMock()
    pyright.get_diagnostics.return_value = [
        Diagnostic(
            file_path=str(source.resolve()),
            range=Range(
                start=Position(line=0, character=8),
                end=Position(line=0, character=19),
            ),
            severity="error",
            message="\"OrderedDict\" is not defined",
            code="reportUndefinedVariable",
        )
    ]
    pyright.get_code_actions.return_value = []

    jedi = AsyncMock()
    jedi.search_names.return_value = [
        ImportSuggestion(
            symbol="OrderedDict",
            module="collections",
            import_statement="from collections import OrderedDict",
        )
    ]

    suggestions = await search.suggest_imports(pyright, jedi, "OrderedDict", str(source))

    assert len(suggestions) == 1
    assert suggestions[0].module == "collections"


@pytest.mark.asyncio
async def test_search_symbols_merges_pyright_and_jedi_results() -> None:
    """Ensure symbol search merges and de-duplicates results across backends."""
    pyright = AsyncMock()
    jedi = AsyncMock()
    shared = SymbolInfo(
        name="Widget",
        kind="class",
        file_path="/repo/a.py",
        range=Range(start=Position(line=0, character=0), end=Position(line=0, character=6)),
        container=None,
    )
    pyright.workspace_symbol.return_value = [shared]
    jedi.search_symbols.return_value = [shared, SymbolInfo(
        name="WidgetFactory",
        kind="function",
        file_path="/repo/b.py",
        range=Range(start=Position(line=3, character=0), end=Position(line=3, character=13)),
        container=None,
    )]

    result = await search.search_symbols(pyright, jedi, "Widget")

    assert [item.name for item in result.items] == ["Widget", "WidgetFactory"]
    assert result.total_count == 2
    assert result.backend_failures == []

    limited = await search.search_symbols(pyright, jedi, "Widget", limit=1)
    assert [item.name for item in limited.items] == ["Widget"]
    assert limited.total_count == 2
    assert limited.truncated is True


# ── PR 3-B: Invalid-input / failure-path unit tests ──


@pytest.mark.asyncio
async def test_search_symbols_both_fail_reports_backend_failures() -> None:
    """When both backends raise, preserve stable failure provenance."""
    pyright = AsyncMock()
    jedi = AsyncMock()
    pyright.workspace_symbol.side_effect = RuntimeError("pyright crashed")
    jedi.search_symbols.side_effect = RuntimeError("jedi crashed")

    result = await search.search_symbols(pyright, jedi, "Widget")

    assert result.items == []
    assert [(failure.backend, failure.operation, failure.error_type) for failure in result.backend_failures] == [
        ("pyright", "workspace_symbol", "RuntimeError"),
        ("jedi", "search_symbols", "RuntimeError"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["dead_code_detection", "unused_symbol_sweep"])
async def test_symbol_scans_report_parse_failures(tool_name: str, tmp_path: Path) -> None:
    """A malformed file is a visible partial scan, not an empty success."""
    invalid = tmp_path / "invalid.py"
    invalid.write_text("def broken(:\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])

    result = await getattr(search, tool_name)(pyright, _config(tmp_path), str(invalid))

    assert result.items == []
    assert len(result.scan_failures) == 1
    assert result.scan_failures[0].file_path == str(invalid.resolve())
    assert result.scan_failures[0].phase == "symbol_scan"
    assert result.scan_failures[0].error_type == "SyntaxError"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["dead_code_detection", "unused_symbol_sweep"])
async def test_symbol_scans_report_missing_files(tool_name: str, tmp_path: Path) -> None:
    """An explicitly requested missing file remains visible in scan metadata."""
    missing = tmp_path / "missing.py"
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])

    result = await getattr(search, tool_name)(pyright, _config(tmp_path), str(missing))

    assert result.items == []
    assert len(result.scan_failures) == 1
    assert result.scan_failures[0].file_path == str(missing.resolve())
    assert result.scan_failures[0].phase == "resolve"
    assert result.scan_failures[0].error_type == "FileNotFoundError"
    pyright.get_diagnostics.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["dead_code_detection", "unused_symbol_sweep"])
async def test_symbol_scans_report_missing_directory(tool_name: str, tmp_path: Path) -> None:
    """A nonexistent directory is a scan failure, never a clean empty result."""
    missing_root = tmp_path / "no-such-dir"
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])

    result = await getattr(search, tool_name)(pyright, _config(tmp_path), directory=str(missing_root))

    assert result.items == []
    assert [(f.file_path, f.phase, f.error_type) for f in result.scan_failures] == [
        (str(missing_root.resolve()), "resolve", "FileNotFoundError")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["dead_code_detection", "unused_symbol_sweep"])
async def test_symbol_scans_report_missing_file_paths_member(tool_name: str, tmp_path: Path) -> None:
    """A missing file_paths member is reported while the present members are still scanned."""
    present = tmp_path / "present.py"
    present.write_text("VALUE = 1\n", encoding="utf-8")
    missing = tmp_path / "missing.py"
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])
    pyright.get_references.return_value = [_location(tmp_path / "other.py", 0, 0)]

    result = await getattr(search, tool_name)(
        pyright, _config(tmp_path), file_paths=[str(present), str(missing)]
    )

    assert [(f.file_path, f.phase) for f in result.scan_failures] == [(str(missing.resolve()), "resolve")]
    pyright.get_references.assert_awaited()


@pytest.mark.asyncio
async def test_unused_symbol_sweep_flags_unreferenced_exports(tmp_path: Path) -> None:
    """Public exports with no cross-file references are flagged."""
    source = tmp_path / "api.py"
    source.write_text(
        "def public_unused():\n    return 1\n\nclass PublicWidget:\n    pass\n",
        encoding="utf-8",
    )

    pyright = AsyncMock()
    pyright.get_references.return_value = []

    result = await search.unused_symbol_sweep(pyright, _config(tmp_path), str(source))

    names = {item.name for item in result.items}
    assert "public_unused" in names
    assert "PublicWidget" in names


@pytest.mark.asyncio
async def test_unused_symbol_sweep_reports_reference_failures(tmp_path: Path) -> None:
    source = tmp_path / "api.py"
    source.write_text("def public_name():\n    return 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_references.side_effect = PyrightError("backend unavailable")

    result = await search.unused_symbol_sweep(pyright, _config(tmp_path), str(source))

    assert len(result.scan_failures) == 1
    assert result.scan_failures[0].subject == "public_name"


@pytest.mark.asyncio
async def test_unused_symbol_sweep_opens_every_target_before_querying_references(tmp_path: Path) -> None:
    """Every target is opened before the first reference lookup, so cold and warm sessions agree."""
    first = tmp_path / "a.py"
    first.write_text("def alpha():\n    return 1\n", encoding="utf-8")
    second = tmp_path / "b.py"
    second.write_text("def beta():\n    return 2\n", encoding="utf-8")
    calls: list[tuple[str, str]] = []

    async def _open(file_path: str) -> None:
        calls.append(("open", file_path))

    async def _references(file_path: str, line: int, char: int, include_declaration: bool) -> list[Location]:
        calls.append(("references", file_path))
        return []

    pyright = AsyncMock()
    pyright.ensure_file_open.side_effect = _open
    pyright.get_references.side_effect = _references

    result = await search.unused_symbol_sweep(pyright, _config(tmp_path), file_paths=[str(first), str(second)])

    first_reference = next(index for index, (kind, _path) in enumerate(calls) if kind == "references")
    opened = [path for kind, path in calls[:first_reference] if kind == "open"]
    assert sorted(opened) == sorted([str(first.resolve()), str(second.resolve())])
    assert all(kind == "references" for kind, _path in calls[first_reference:])
    assert {item.name for item in result.items} == {"alpha", "beta"}


@pytest.mark.asyncio
async def test_unused_symbol_sweep_reports_open_failures_and_skips_that_file(tmp_path: Path) -> None:
    """A file Pyright cannot open is a phase="open" failure; its symbols are not queried, the others still are."""
    broken = tmp_path / "broken.py"
    broken.write_text("def hidden():\n    return 1\n", encoding="utf-8")
    healthy = tmp_path / "healthy.py"
    healthy.write_text("def visible():\n    return 2\n", encoding="utf-8")

    async def _open(file_path: str) -> None:
        if Path(file_path) == broken.resolve():
            raise PyrightError("Cannot read file")

    pyright = AsyncMock()
    pyright.ensure_file_open.side_effect = _open
    pyright.get_references.return_value = []

    result = await search.unused_symbol_sweep(pyright, _config(tmp_path), file_paths=[str(broken), str(healthy)])

    assert [(f.file_path, f.phase, f.error_type) for f in result.scan_failures] == [
        (str(broken.resolve()), "open", "PyrightError")
    ]
    queried = {call.args[0] for call in pyright.get_references.await_args_list}
    assert queried == {str(healthy.resolve())}
    assert {item.name for item in result.items} == {"visible"}


@pytest.mark.asyncio
async def test_unused_symbol_sweep_ignores_cross_file_referenced_exports(tmp_path: Path) -> None:
    """A symbol referenced from another file is not flagged."""
    source = tmp_path / "api.py"
    source.write_text("def used():\n    return 1\n", encoding="utf-8")
    other = tmp_path / "caller.py"

    pyright = AsyncMock()
    pyright.get_references.return_value = [_location(other, 0, 0)]

    result = await search.unused_symbol_sweep(pyright, _config(tmp_path), str(source))

    assert result.items == []


@pytest.mark.asyncio
async def test_unused_symbol_sweep_skips_externally_registered_symbols(tmp_path: Path) -> None:
    """Symbols decorated by an external registrar (mcp/tool) are skipped."""
    source = tmp_path / "api.py"
    source.write_text(
        "import mcp\n\n@mcp.tool\ndef registered():\n    return 1\n\ndef plain_unused():\n    return 2\n",
        encoding="utf-8",
    )

    pyright = AsyncMock()
    pyright.get_references.return_value = []

    result = await search.unused_symbol_sweep(pyright, _config(tmp_path), str(source))

    names = {item.name for item in result.items}
    assert "registered" not in names
    assert "plain_unused" in names


@pytest.mark.asyncio
async def test_unused_symbol_sweep_respects_dunder_all(tmp_path: Path) -> None:
    """Only __all__-listed names are in scope when the module defines __all__."""
    source = tmp_path / "api.py"
    source.write_text(
        '__all__ = ["exported"]\n\ndef exported():\n    return 1\n\ndef not_exported():\n    return 2\n',
        encoding="utf-8",
    )

    pyright = AsyncMock()
    pyright.get_references.return_value = []

    result = await search.unused_symbol_sweep(pyright, _config(tmp_path), str(source))

    names = {item.name for item in result.items}
    assert names == {"exported"}


def _touch(root: Path, *relative: str) -> None:
    for rel in relative:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("X = 1\n", encoding="utf-8")


def _relative_names(root: Path, files: list[Path]) -> set[str]:
    return {path.resolve().relative_to(root.resolve()).as_posix() for path in files}


@pytest.mark.parametrize(
    ("relative", "expected"),
    [
        ("tests/test_a.py", True),
        ("src/a_test.py", True),
        ("src/conftest.py", True),
        ("tests/fixtures/models.py", True),
        ("tests/helpers.py", True),
        ("test/util.py", True),
        ("pkg/tests/deep/nested/mod.py", True),
        ("src/models.py", False),
        ("src/contest.py", False),
        ("latest/x.py", False),
        ("src/testing/x.py", False),
        ("src/tester.py", False),
    ],
)
def test_is_test_file_uses_root_relative_directories(tmp_path: Path, relative: str, expected: bool) -> None:
    """Directory components below the root named tests/test mark a module as a test file."""
    assert is_test_file(tmp_path / relative, resolved_root=tmp_path.resolve()) is expected


def test_is_test_file_without_root_or_outside_root_uses_filename_rule_only(tmp_path: Path) -> None:
    """No root, or a path outside the root, never applies the directory rule."""
    assert is_test_file(tmp_path / "tests" / "fixtures" / "models.py", resolved_root=None) is False
    assert is_test_file(tmp_path / "tests" / "test_a.py", resolved_root=None) is True
    other = tmp_path / "elsewhere"
    assert is_test_file(tmp_path / "tests" / "fixtures" / "models.py", resolved_root=other.resolve()) is False


def test_is_test_file_directory_case_follows_platform_normcase(tmp_path: Path) -> None:
    """Windows compares directory names case-insensitively; POSIX is exact."""
    expected = os.path.normcase("Tests") == os.path.normcase("tests")
    resolved_root = tmp_path.resolve()
    assert is_test_file(tmp_path / "Tests" / "helpers.py", resolved_root=resolved_root) is expected
    assert is_test_file(tmp_path / "tests" / "helpers.py", resolved_root=resolved_root) is True


@pytest.mark.parametrize("error_type", [OSError, ValueError])
def test_resolve_target_files_falls_back_to_filenames_when_root_cannot_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_type: type[Exception],
) -> None:
    _touch(tmp_path, "src/models.py", "tests/helpers.py", "tests/test_x.py")
    config = _config(tmp_path)
    original_resolve = type(tmp_path).resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        if path == config.workspace_root:
            raise error_type("root resolution failed")
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(type(tmp_path), "resolve", resolve)
    result = resolve_target_files(None, None, None, config, exclude_test_files=True)

    assert result.files == [tmp_path / "src/models.py", tmp_path / "tests/helpers.py"]
    assert result.failures == []


@pytest.mark.parametrize("error_type", [OSError, ValueError])
def test_is_test_file_preserves_filename_priority_when_candidate_cannot_resolve(
    tmp_path: Path, error_type: type[Exception],
) -> None:
    resolved_root = resolve_test_filter_root(tmp_path)
    assert resolved_root is not None
    inside_tests = tmp_path / "tests"
    with patch.object(type(tmp_path), "resolve", autospec=True, side_effect=error_type) as resolve:
        assert is_test_file(inside_tests / "test_example.py", resolved_root=resolved_root) is True
        assert is_test_file(inside_tests / "helper.py", resolved_root=resolved_root) is False
        resolve.assert_called_once_with(inside_tests / "helper.py")


def test_resolve_target_files_excludes_non_test_named_modules_under_tests_dirs(tmp_path: Path) -> None:
    """Fixture/helper modules under tests/ or test/ are not sweep targets; the flag off keeps them."""
    _touch(
        tmp_path,
        "src/models.py",
        "tests/test_x.py",
        "tests/helpers.py",
        "tests/fixtures/models.py",
        "test/util.py",
    )

    config = _config(tmp_path)
    with patch.object(type(tmp_path), "resolve", autospec=True, side_effect=type(tmp_path).resolve) as resolve:
        excluded = resolve_target_files(None, None, None, config, exclude_test_files=True)
        excluded_root_resolves = resolve.call_args_list.count(call(config.workspace_root))
        resolve.reset_mock()
        included = resolve_target_files(None, None, None, config, exclude_test_files=False)
        included_root_resolves = resolve.call_args_list.count(call(config.workspace_root))

    assert _relative_names(tmp_path, excluded.files) == {"src/models.py"}
    assert _relative_names(tmp_path, included.files) == {
        "src/models.py",
        "tests/test_x.py",
        "tests/helpers.py",
        "tests/fixtures/models.py",
        "test/util.py",
    }
    assert excluded_root_resolves == 1
    assert included_root_resolves == 0


def test_resolve_target_files_workspace_inside_tests_directory_is_not_wholly_excluded(tmp_path: Path) -> None:
    """Only components below the workspace root count, so a root under tests/ keeps its sources."""
    workspace = tmp_path / "tests" / "proj"
    _touch(workspace, "src/models.py", "tests/fix.py")

    result = resolve_target_files(None, None, None, _config(workspace), exclude_test_files=True)

    assert _relative_names(workspace, result.files) == {"src/models.py"}


def test_resolve_target_files_applies_directory_rule_to_explicit_paths(tmp_path: Path) -> None:
    """Explicit file_path/file_paths follow the same rule relative to the workspace root."""
    _touch(tmp_path, "src/models.py", "tests/fixtures/models.py")
    fixture = tmp_path / "tests" / "fixtures" / "models.py"
    source = tmp_path / "src" / "models.py"
    config = _config(tmp_path)

    assert resolve_target_files(str(fixture), None, None, config, exclude_test_files=True).files == []
    assert resolve_target_files(str(fixture), None, None, config, exclude_test_files=False).files == [fixture.resolve()]
    with patch.object(type(tmp_path), "resolve", autospec=True, side_effect=type(tmp_path).resolve) as resolve:
        both = resolve_target_files(None, [str(fixture), str(source)], None, config, exclude_test_files=True)
        root_resolves = resolve.call_args_list.count(call(config.workspace_root))

    assert both.files == [source.resolve()]
    assert root_resolves == 1


def test_resolve_target_files_directory_override_is_the_relative_root(tmp_path: Path) -> None:
    """An explicit directory defines which directory components count."""
    inner = tmp_path / "tests" / "proj"
    _touch(inner, "src/models.py", "tests/fix.py")

    config = _config(tmp_path)
    resolved_inner = inner.resolve()
    with patch.object(type(tmp_path), "resolve", autospec=True, side_effect=type(tmp_path).resolve) as resolve:
        result = resolve_target_files(None, None, str(inner), config, exclude_test_files=True)
        root_resolves = sum(
            invocation in (call(inner), call(resolved_inner)) for invocation in resolve.call_args_list
        )

    assert _relative_names(inner, result.files) == {"src/models.py"}
    assert root_resolves == 1


@pytest.mark.asyncio
async def test_sweeps_skip_fixture_modules_under_tests_directory(tmp_path: Path) -> None:
    """unused_symbol_sweep and dead_code_detection do not report fixture classes under tests/fixtures."""
    fixture = tmp_path / "tests" / "fixtures" / "models.py"
    fixture.parent.mkdir(parents=True)
    fixture.write_text("class FixtureModel:\n    pass\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = many_returning([])
    pyright.get_references.return_value = []
    config = _config(tmp_path)

    sweep = await search.unused_symbol_sweep(pyright, config)
    dead = await search.dead_code_detection(pyright, config)
    sweep_all = await search.unused_symbol_sweep(pyright, config, exclude_test_files=False)

    assert [item.name for item in sweep.items] == []
    assert [item.name for item in dead.items] == []
    assert "FixtureModel" in {item.name for item in sweep_all.items}


@pytest.mark.asyncio
async def test_dead_code_detection_fetches_diagnostics_in_one_bounded_batch(tmp_path: Path) -> None:
    """Diagnostics go through one get_diagnostics_with_hints_many call, so open documents resync once."""
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("VALUE = 1\n", encoding="utf-8")
    second.write_text("OTHER = 2\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [[], []]
    pyright.get_references.return_value = [_location(tmp_path / "x.py", 0, 0)]

    await search.dead_code_detection(pyright, _config(tmp_path), directory=str(tmp_path))

    pyright.get_diagnostics_with_hints_many.assert_awaited_once_with(
        [str(first.resolve()), str(second.resolve())], concurrency=10
    )
    pyright.get_diagnostics.assert_not_awaited()


@pytest.mark.asyncio
async def test_dead_code_detection_propagates_cancellation(tmp_path: Path) -> None:
    source = tmp_path / "sample.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await search.dead_code_detection(pyright, _config(tmp_path), str(source))


@pytest.mark.asyncio
async def test_dead_code_detection_records_per_file_failure_and_filters_foreign_diagnostics(
    tmp_path: Path,
) -> None:
    good = tmp_path / "good.py"
    bad = tmp_path / "bad.py"
    good.write_text("VALUE = 1\n", encoding="utf-8")
    bad.write_text("OTHER = 2\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [
        PyrightError("boom"),  # bad.py sorts first
        [
            Diagnostic(
                file_path=str(tmp_path / "elsewhere.py"),
                range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
                severity="warning",
                message='"Foreign" is not accessed',
                code=None,
            )
        ],
    ]
    pyright.get_references.return_value = [_location(tmp_path / "x.py", 0, 0)]

    result = await search.dead_code_detection(pyright, _config(tmp_path), directory=str(tmp_path))

    assert [(f.file_path, f.phase, f.error_type) for f in result.scan_failures] == [
        (str(bad.resolve()), "diagnostics", "PyrightError")
    ]
    assert all(item.file_path != str(tmp_path / "elsewhere.py") for item in result.items)


def _unused(source: str, path: Path, line: int, name: str, severity: str = "hint") -> Diagnostic:
    column = source.splitlines()[line].find(name)
    return Diagnostic(
        file_path=str(path.resolve()),
        range=Range(
            start=Position(line=line, character=column),
            end=Position(line=line, character=column + len(name)),
        ),
        severity=severity,
        message=f'"{name}" is not accessed',
        code=None,
        tags=[1] if severity == "hint" else [],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "line", "name", "reported"),
    [
        pytest.param("def f():\n    value = 1\n", 1, "value", True, id="assignment"),
        pytest.param("def f():\n    value: int = 1\n", 1, "value", True, id="annotated"),
        pytest.param("def f():\n    if (value := 1):\n        pass\n", 1, "value", True, id="walrus"),
        pytest.param("def f():\n    with g() as value:\n        pass\n", 1, "value", True, id="with-as"),
        pytest.param(
            "def f():\n    try:\n        pass\n    except E as value:\n        pass\n",
            3, "value", True, id="except-as",
        ),
        pytest.param("def f(value):\n    pass\n", 0, "value", False, id="parameter"),
        pytest.param("def f(value):\n    value = 1\n", 1, "value", False, id="rebound-parameter"),
        pytest.param("def f():\n    _value = 1\n", 1, "_value", False, id="underscore"),
        pytest.param("def f():\n    import os\n", 1, "os", False, id="import"),
        pytest.param("def f():\n    @d\n    def inner():\n        pass\n", 2, "inner", False, id="nested-def"),
        pytest.param("def f():\n    class Local:\n        pass\n", 1, "Local", False, id="nested-class"),
        pytest.param("value = 1\n", 0, "value", False, id="module-level"),
        pytest.param("class C:\n    value = 1\n", 1, "value", False, id="class-level"),
        pytest.param("def f():\n    for value in x:\n        pass\n", 1, "value", False, id="for-target"),
        pytest.param("def f():\n    value, other = x\n", 1, "value", False, id="unpacking"),
        pytest.param("def f():\n    value = 1\n    return locals()\n", 1, "value", False, id="locals-scope"),
        pytest.param("def f():\n    global value\n    value = 1\n", 2, "value", False, id="global"),
    ],
)
async def test_dead_code_detection_reports_only_unused_local_variables_from_hints(
    tmp_path: Path, source: str, line: int, name: str, reported: bool
) -> None:
    """An unused hint becomes an item only for a removable function-local binding."""
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [[_unused(source, path, line, name)]]
    pyright.get_references.return_value = [_location(tmp_path / "x.py", 0, 0)]

    result = await search.dead_code_detection(pyright, _config(tmp_path), str(path))

    assert [(item.name, item.kind) for item in result.items] == ([(name, "variable")] if reported else [])


@pytest.mark.asyncio
async def test_dead_code_detection_ignores_unreachable_hints_and_keeps_rule_diagnostics(tmp_path: Path) -> None:
    """Unreachable hints add nothing; a configured rule's diagnostic wins over the hint for its binding."""
    source = "def f():\n    value = 1\n    return\n    print()\n"
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")
    unreachable = _unused(source, path, 3, "print").model_copy(update={"message": "Code is unreachable"})
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [
        [_unused(source, path, 1, "value", "warning"), _unused(source, path, 1, "value"), unreachable]
    ]
    pyright.get_references.return_value = [_location(tmp_path / "x.py", 0, 0)]

    result = await search.dead_code_detection(pyright, _config(tmp_path), str(path))

    assert [(item.name, item.kind) for item in result.items] == [("value", "symbol")]


@pytest.mark.asyncio
async def test_dead_code_detection_applies_exclude_patterns_to_diagnostic_items(tmp_path: Path) -> None:
    """exclude_patterns drops an unused local, not only a reference-count candidate."""
    source = "def f():\n    skipped = 1\n    kept = 2\n"
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [
        [_unused(source, path, 1, "skipped"), _unused(source, path, 2, "kept")]
    ]
    pyright.get_references.return_value = [_location(tmp_path / "x.py", 0, 0)]

    result = await search.dead_code_detection(
        pyright, _config(tmp_path), str(path), exclude_patterns=["^skip"]
    )

    assert [item.name for item in result.items] == ["kept"]
