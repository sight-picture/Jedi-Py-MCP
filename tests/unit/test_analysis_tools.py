"""Unit tests for analysis tool orchestration and fallback behavior."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.errors import PyrightError, ToolInputError
from python_refactor_mcp.models import (
    CompletionItem,
    Diagnostic,
    DocumentationResult,
    DocumentHighlight,
    InlayHint,
    Location,
    ParameterInfo,
    Position,
    Range,
    SemanticToken,
    SignatureInfo,
    TypeInfo,
)
from python_refactor_mcp.tools import analysis
from tests.helpers import make_location as _location
from tests.helpers import many_from as _many_from


@pytest.mark.asyncio
async def test_find_references_falls_back_to_jedi_when_pyright_is_empty() -> None:
    """Ensure Jedi fallback runs when Pyright returns no references."""
    pyright = AsyncMock()
    jedi = AsyncMock()
    pyright.get_references.return_value = []
    jedi.get_references.return_value = [_location("/repo/a.py", 2, 1)]

    result = await analysis.find_references(pyright, jedi, "/repo/a.py", 2, 1)

    assert result.source == "jedi"
    assert result.total_count == 1
    pyright.get_references.assert_awaited_once()
    jedi.get_references.assert_awaited_once()


@pytest.mark.asyncio
async def test_find_references_merges_and_deduplicates_results() -> None:
    """Ensure merged reference results are de-duplicated and sorted."""
    pyright = AsyncMock()
    jedi = AsyncMock()

    shared = _location("/repo/a.py", 1, 2)
    pyright.get_references.return_value = [shared]
    jedi.get_references.return_value = [shared, _location("/repo/b.py", 3, 4)]

    result = await analysis.find_references(pyright, jedi, "/repo/a.py", 1, 2)

    assert result.source == "combined"
    assert result.total_count == 2
    assert [item.file_path for item in result.references] == ["/repo/a.py", "/repo/b.py"]


@pytest.mark.asyncio
async def test_find_references_keeps_pyright_results_when_jedi_fails() -> None:
    """Ensure Jedi errors do not fail a successful Pyright reference lookup."""
    pyright = AsyncMock()
    jedi = AsyncMock()

    pyright.get_references.return_value = [_location("/repo/a.py", 1, 2)]
    jedi.get_references.side_effect = RuntimeError("jedi failed")

    result = await analysis.find_references(pyright, jedi, "/repo/a.py", 1, 2)

    assert result.source == "pyright"
    assert result.total_count == 1
    assert result.references[0].file_path == "/repo/a.py"
    assert [failure.model_dump() for failure in result.backend_failures] == [
        {
            "backend": "jedi",
            "operation": "get_references",
            "error_type": "RuntimeError",
        }
    ]


@pytest.mark.asyncio
async def test_get_type_info_keeps_pyright_result_when_jedi_fails() -> None:
    """Ensure Jedi infer errors do not hide usable Pyright hover info."""
    pyright = AsyncMock()
    jedi = AsyncMock()

    pyright.get_hover.return_value = TypeInfo(
        expression="/repo/a.py:0:0",
        type_string="builtins.int",
        documentation=None,
        source="pyright",
    )
    jedi.infer_type.side_effect = RuntimeError("jedi failed")

    result = await analysis.get_type_info(pyright, jedi, "/repo/a.py", 0, 0)

    assert result.type_string == "builtins.int"
    assert result.source == "pyright"


@pytest.mark.asyncio
async def test_get_type_info_uses_jedi_when_pyright_is_unknown() -> None:
    """Ensure unknown Pyright hover falls back to Jedi inference."""
    pyright = AsyncMock()
    jedi = AsyncMock()

    pyright.get_hover.return_value = TypeInfo(
        expression="/repo/a.py:0:0",
        type_string="Unknown",
        documentation=None,
        source="pyright",
    )
    inferred = TypeInfo(
        expression="/repo/a.py:0:0",
        type_string="module.symbol.Type",
        documentation="doc",
        source="jedi",
    )
    jedi.infer_type.return_value = inferred

    result = await analysis.get_type_info(pyright, jedi, "/repo/a.py", 0, 0)

    assert result is inferred
    jedi.infer_type.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_diagnostics_filters_and_sorts(tmp_path: Path) -> None:
    """Ensure diagnostics filtering is case-insensitive and output is sorted."""
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [[
        Diagnostic(
            file_path="/repo/b.py",
            range=Range(start=Position(line=9, character=0), end=Position(line=9, character=1)),
            severity="warning",
            message="warn",
            code=None,
        ),
        Diagnostic(
            file_path="/repo/a.py",
            range=Range(start=Position(line=1, character=1), end=Position(line=1, character=3)),
            severity="warning",
            message="warn2",
            code=None,
        ),
        Diagnostic(
            file_path="/repo/a.py",
            range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
            severity="error",
            message="err",
            code=None,
        ),
    ]]

    filtered = await analysis.get_diagnostics(pyright, severity_filter="warning", config=_config(tmp_path))

    assert [(item.file_path, item.range.start.line) for item in filtered] == [
        ("/repo/a.py", 1),
        ("/repo/b.py", 9),
    ]


@pytest.mark.asyncio
async def test_get_diagnostics_rejects_invalid_severity() -> None:
    """Ensure invalid severity values fail fast with a clear error."""
    pyright = AsyncMock()

    with pytest.raises(ToolInputError, match=r"Invalid severity_filter.*\(parameter: severity_filter\)"):
        await analysis.get_diagnostics(pyright, severity_filter="critical")


@pytest.mark.asyncio
@pytest.mark.parametrize("severity", ["WARNING", " warning "])
async def test_get_diagnostics_rejects_non_exact_severity(severity: str) -> None:
    """Backend accepts exactly the MCP Literal set: no case folding or whitespace stripping."""
    pyright = AsyncMock()

    with pytest.raises(ToolInputError, match=r"Invalid severity_filter.*\(parameter: severity_filter\)"):
        await analysis.get_diagnostics(pyright, severity_filter=severity)

    pyright.get_diagnostics_with_hints.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_diagnostics_rejects_file_path_and_file_paths() -> None:
    """Mutually exclusive path parameters are rejected as ToolInputError naming both."""
    pyright = AsyncMock()

    with pytest.raises(ToolInputError, match="file_path, file_paths"):
        await analysis.get_diagnostics(pyright, file_path="a.py", file_paths=["b.py"])


@pytest.mark.asyncio
async def test_get_completions_sorts_results() -> None:
    """Ensure completions are returned in stable sorted order."""
    pyright = AsyncMock()
    pyright.get_completions.return_value = [
        CompletionItem(label="zeta", kind="function", detail=None, insert_text="zeta", documentation=None),
        CompletionItem(label="alpha", kind="function", detail=None, insert_text="alpha", documentation=None),
    ]

    result = await analysis.get_completions(pyright, "/repo/a.py", 0, 0)

    assert [item.label for item in result] == ["alpha", "zeta"]


@pytest.mark.asyncio
async def test_get_signature_help_passthrough() -> None:
    """Ensure signature help is returned unchanged from the analysis backend."""
    pyright = AsyncMock()
    signature = SignatureInfo(
        label="f(a: int, b: str)",
        parameters=[ParameterInfo(label="a: int"), ParameterInfo(label="b: str")],
        active_parameter=1,
        active_signature=0,
        documentation="doc",
    )
    pyright.get_signature_help.return_value = signature

    result = await analysis.get_signature_help(pyright, "/repo/a.py", 1, 5)

    assert result is signature


@pytest.mark.asyncio
async def test_get_documentation_passthrough() -> None:
    """Ensure Jedi documentation lookup is passed through unchanged."""
    jedi = AsyncMock()
    docs = DocumentationResult(file_path="/repo/a.py", line=0, character=0, entries=[])
    jedi.get_help.return_value = docs

    result = await analysis.get_documentation(jedi, "/repo/a.py", 0, 0)

    assert result is docs


@pytest.mark.asyncio
async def test_get_document_highlights_sorted() -> None:
    """Ensure highlight output is sorted deterministically."""
    pyright = AsyncMock()
    pyright.get_document_highlights.return_value = [
        DocumentHighlight(
            range=Range(start=Position(line=2, character=1), end=Position(line=2, character=3)),
            kind="read",
        ),
        DocumentHighlight(
            range=Range(start=Position(line=1, character=1), end=Position(line=1, character=3)),
            kind="write",
        ),
    ]

    result = await analysis.get_document_highlights(pyright, "/repo/a.py", 0, 0)

    assert [item.range.start.line for item in result] == [1, 2]


@pytest.mark.asyncio
async def test_get_inlay_hints_sorted() -> None:
    """Ensure inlay hints are sorted by position and label."""
    pyright = AsyncMock()
    pyright.get_inlay_hints.return_value = [
        InlayHint(position=Position(line=2, character=1), label=": int"),
        InlayHint(position=Position(line=1, character=1), label=": str"),
    ]

    result = await analysis.get_inlay_hints(pyright, "/repo/a.py", 0, 0, 3, 0)

    assert [item.position.line for item in result] == [1, 2]


@pytest.mark.asyncio
async def test_get_semantic_tokens_sorted() -> None:
    """Ensure semantic tokens are sorted by source position."""
    pyright = AsyncMock()
    pyright.get_semantic_tokens.return_value = [
        SemanticToken(
            range=Range(start=Position(line=3, character=1), end=Position(line=3, character=2)),
            token_type="variable",
            modifiers=[],
        ),
        SemanticToken(
            range=Range(start=Position(line=1, character=1), end=Position(line=1, character=2)),
            token_type="function",
            modifiers=[],
        ),
    ]

    result = await analysis.get_semantic_tokens(pyright, "/repo/a.py")

    assert [item.range.start.line for item in result] == [1, 3]


@pytest.mark.asyncio
async def test_get_workspace_diagnostics_aggregates_by_file(tmp_path: Path) -> None:
    """Ensure workspace diagnostics are aggregated into per-file counts."""
    file_a = tmp_path / "a.py"
    file_b = tmp_path / "b.py"
    file_a.write_text("x = 1\n", encoding="utf-8")
    file_b.write_text("y = 2\n", encoding="utf-8")

    pyright = AsyncMock()

    async def _diagnostics_for(file_path: str | None) -> list[Diagnostic]:
        if file_path == str(file_a.resolve()):
            return [
                Diagnostic(
                    file_path=str(file_a.resolve()),
                    range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
                    severity="error",
                    message="err",
                    code=None,
                ),
                Diagnostic(
                    file_path=str(file_a.resolve()),
                    range=Range(start=Position(line=0, character=2), end=Position(line=0, character=3)),
                    severity="warning",
                    message="warn",
                    code=None,
                ),
            ]
        if file_path == str(file_b.resolve()):
            return [
                Diagnostic(
                    file_path=str(file_b.resolve()),
                    range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
                    severity="hint",
                    message="hint",
                    code=None,
                )
            ]
        return []

    pyright.get_diagnostics_with_hints_many.side_effect = _many_from(_diagnostics_for)
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=tmp_path / ".venv" / "Scripts" / "python.exe",
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )

    result = await analysis.get_workspace_diagnostics(pyright, config)

    assert [(item.file_path, item.total_count) for item in result.items] == [
        (str(file_a.resolve()), 2),
        (str(file_b.resolve()), 1),
    ]
    assert result.scan_failures == []


@pytest.mark.asyncio
async def test_get_workspace_diagnostics_reports_failed_file_as_scan_failure(tmp_path: Path) -> None:
    """A file whose diagnostics raise is reported in scan_failures; others still aggregate."""
    file_a = tmp_path / "a.py"
    file_b = tmp_path / "b.py"
    file_a.write_text("x = 1\n", encoding="utf-8")
    file_b.write_text("y = 2\n", encoding="utf-8")

    pyright = AsyncMock()

    async def _diagnostics_for(file_path: str | None) -> list[Diagnostic]:
        if file_path == str(file_b.resolve()):
            raise PyrightError("publishDiagnostics for b.py not received within 5.0s")
        return [
            Diagnostic(
                file_path=str(file_a.resolve()),
                range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
                severity="error",
                message="err",
                code=None,
            )
        ]

    pyright.get_diagnostics_with_hints_many.side_effect = _many_from(_diagnostics_for)
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=tmp_path / ".venv" / "Scripts" / "python.exe",
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )

    result = await analysis.get_workspace_diagnostics(pyright, config)

    assert [(item.file_path, item.total_count) for item in result.items] == [(str(file_a.resolve()), 1)]
    assert [failure.model_dump() for failure in result.scan_failures] == [
        {
            "file_path": str(file_b.resolve()),
            "phase": "diagnostics",
            "error_type": "PyrightError",
            "subject": None,
        }
    ]


# ── PR 3-B: Invalid-input / failure-path unit tests ──


@pytest.mark.asyncio
async def test_find_references_jedi_fallback_exception_returns_partial() -> None:
    """When Pyright finds nothing and Jedi raises, return empty result."""
    pyright = AsyncMock()
    jedi = AsyncMock()
    pyright.get_references.return_value = []
    jedi.get_references.side_effect = RuntimeError("Jedi crashed")

    result = await analysis.find_references(pyright, jedi, "/repo/a.py", 0, 0)

    assert result.references == []
    assert result.total_count == 0
    assert [failure.model_dump() for failure in result.backend_failures] == [
        {
            "backend": "jedi",
            "operation": "get_references",
            "error_type": "RuntimeError",
        }
    ]


@pytest.mark.asyncio
async def test_get_type_info_both_backends_fail_returns_unknown() -> None:
    """When Pyright returns Unknown and Jedi raises, return Unknown TypeInfo."""
    pyright = AsyncMock()
    jedi = AsyncMock()
    pyright.get_hover.return_value = TypeInfo(
        expression="/repo/a.py:0:0",
        type_string="Unknown",
        documentation=None,
        source="pyright",
    )
    jedi.infer_type.side_effect = RuntimeError("Jedi crashed")

    result = await analysis.get_type_info(pyright, jedi, "/repo/a.py", 0, 0)

    assert result.type_string == "Unknown"


# ── find_type_users (inverse of find_references — site classifier) ──


def _foo_locations(file_path: str) -> dict[str, list[Location]]:
    """Parse the bundled Foo-usage fixture and return Locations by expected kind.

    The fixture file is constructed by ``_write_foo_fixture`` below; this helper finds
    every ``Foo`` ``Name`` node and groups them so tests can pass the right Locations
    to a mocked Pyright backend. Both sides use 0-based positions.
    """
    import ast as _ast

    from python_refactor_mcp.models import Location as _Location  # local re-import for clarity
    from python_refactor_mcp.models import Position as _Position
    from python_refactor_mcp.models import Range as _Range

    source = Path(file_path).read_text(encoding="utf-8")
    tree = _ast.parse(source)

    parents: dict[int, _ast.AST] = {}
    for parent in _ast.walk(tree):
        for child in _ast.iter_child_nodes(parent):
            parents[id(child)] = parent

    # Buckets the fixture is expected to emit.
    out: dict[str, list[_Location]] = {
        "annotation": [],
        "instantiation": [],
        "subclass": [],
        "other": [],
    }
    annotation_roots: set[int] = set()
    for node in _ast.walk(tree):
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            if node.returns is not None:
                annotation_roots.add(id(node.returns))
            for arg in (*node.args.args, *node.args.kwonlyargs):
                if arg.annotation is not None:
                    annotation_roots.add(id(arg.annotation))
        elif isinstance(node, _ast.AnnAssign) and node.annotation is not None:
            annotation_roots.add(id(node.annotation))
    subclass_bases: set[int] = set()
    for node in _ast.walk(tree):
        if isinstance(node, _ast.ClassDef):
            for base in node.bases:
                subclass_bases.add(id(base))

    def _is_descendant(node: _ast.AST, roots: set[int]) -> bool:
        cur: _ast.AST | None = node
        while cur is not None:
            if id(cur) in roots:
                return True
            cur = parents.get(id(cur))
        return False

    for node in _ast.walk(tree):
        if not isinstance(node, _ast.Name) or node.id != "Foo":
            continue
        loc = _Location(
            file_path=file_path,
            range=_Range(
                start=_Position(line=node.lineno - 1, character=node.col_offset),
                end=_Position(line=node.lineno - 1, character=node.col_offset + 3),
            ),
        )
        if _is_descendant(node, annotation_roots):
            out["annotation"].append(loc)
        elif _is_descendant(node, subclass_bases):
            out["subclass"].append(loc)
        else:
            parent = parents.get(id(node))
            if isinstance(parent, _ast.Call) and parent.func is node:
                out["instantiation"].append(loc)
            else:
                out["other"].append(loc)
    return out


def _write_foo_fixture(tmp_path: Path) -> Path:
    """Write a Python file with one usage of ``Foo`` per classification bucket."""
    target = tmp_path / "fixture.py"
    target.write_text(
        "\n".join(
            [
                "class Foo:",
                "    pass",
                "",
                "x: Foo = None              # annotation (var)",
                "",
                "def f(y: Foo) -> Foo:      # annotation (param + return)",
                "    return y",
                "",
                "obj = Foo()                # instantiation",
                "",
                "class Bar(Foo):            # subclass",
                "    pass",
                "",
                "ok = isinstance(obj, Foo)  # other (isinstance arg)",
                "",
            ],
        ),
        encoding="utf-8",
    )
    return target


@pytest.mark.asyncio
async def test_find_type_users_classifies_each_bucket(tmp_path: Path) -> None:
    """Each AST context bucket is detected exactly once for the fixture."""
    target = _write_foo_fixture(tmp_path)
    by_kind = _foo_locations(str(target))
    all_refs = [
        loc
        for kind in ("annotation", "instantiation", "subclass", "other")
        for loc in by_kind[kind]
    ]

    pyright = AsyncMock()
    pyright.get_references.return_value = all_refs
    jedi = AsyncMock()
    jedi.get_references.return_value = []  # Pyright already returned hits

    result = await analysis.find_type_users(pyright, jedi, str(target), 0, 6)

    assert result.by_kind["annotation"] == 3  # x:, y:, return
    assert result.by_kind["instantiation"] == 1
    assert result.by_kind["subclass"] == 1
    assert result.by_kind["other"] == 1
    assert result.total_count == 6
    kinds_seen = {site.kind for site in result.sites}
    assert kinds_seen == {"annotation", "instantiation", "subclass", "other"}


@pytest.mark.asyncio
async def test_find_type_users_keeps_readable_sites_when_one_file_is_not_utf8(tmp_path: Path) -> None:
    target = _write_foo_fixture(tmp_path)
    invalid = tmp_path / "invalid.py"
    invalid.write_bytes(b"x: Foo  # \xff\n")
    readable = _foo_locations(str(target))["instantiation"][0]
    pyright = AsyncMock()
    pyright.get_references.return_value = [_location(str(invalid), 0, 3), readable]

    result = await analysis.find_type_users(pyright, AsyncMock(), str(target), 0, 6)

    assert result.by_kind["instantiation"] == 1
    assert result.by_kind["other"] == 1


@pytest.mark.asyncio
async def test_find_type_users_kinds_filter(tmp_path: Path) -> None:
    """`kinds=['instantiation']` returns only that bucket; by_kind still totals all."""
    target = _write_foo_fixture(tmp_path)
    by_kind = _foo_locations(str(target))
    all_refs = [loc for locs in by_kind.values() for loc in locs]

    pyright = AsyncMock()
    pyright.get_references.return_value = all_refs
    jedi = AsyncMock()
    jedi.get_references.return_value = []

    result = await analysis.find_type_users(
        pyright, jedi, str(target), 0, 6, kinds=["instantiation"],
    )

    assert {site.kind for site in result.sites} == {"instantiation"}
    assert result.total_count == 1
    # by_kind always reports every bucket
    assert result.by_kind["annotation"] == 3
    assert result.by_kind["subclass"] == 1
    assert result.by_kind["other"] == 1


@pytest.mark.asyncio
async def test_find_type_users_invalid_kind_raises(tmp_path: Path) -> None:
    """Unknown kind values are rejected with a clear message."""
    target = _write_foo_fixture(tmp_path)
    pyright = AsyncMock()
    jedi = AsyncMock()

    with pytest.raises(ToolInputError, match=r"Unknown kinds.*\(parameter: kinds\)"):
        await analysis.find_type_users(
            pyright, jedi, str(target), 0, 6, kinds=["misuse"],
        )


@pytest.mark.asyncio
async def test_find_type_users_empty_when_no_references(tmp_path: Path) -> None:
    """If Pyright (and Jedi) find nothing, the result has zero sites."""
    target = _write_foo_fixture(tmp_path)
    pyright = AsyncMock()
    pyright.get_references.return_value = []
    jedi = AsyncMock()
    jedi.get_references.return_value = []

    result = await analysis.find_type_users(pyright, jedi, str(target), 0, 6)

    assert result.sites == []
    assert result.total_count == 0
    assert result.by_kind == {kind: 0 for kind in sorted({"annotation", "instantiation", "subclass", "other"})}


@pytest.mark.asyncio
async def test_find_type_users_truncates_to_limit(tmp_path: Path) -> None:
    """`limit` truncates returned sites and sets ``truncated=True``."""
    target = _write_foo_fixture(tmp_path)
    by_kind = _foo_locations(str(target))
    all_refs = [loc for locs in by_kind.values() for loc in locs]

    pyright = AsyncMock()
    pyright.get_references.return_value = all_refs
    jedi = AsyncMock()
    jedi.get_references.return_value = []

    result = await analysis.find_type_users(
        pyright, jedi, str(target), 0, 6, limit=2,
    )

    assert len(result.sites) == 2
    assert result.truncated is True
    # total_count reflects post-filter sites before truncation
    assert result.total_count == 6


@pytest.mark.asyncio
async def test_find_type_users_unparsable_file_classifies_other(tmp_path: Path) -> None:
    """A file that fails to parse falls back to ``other`` for sites in that file."""
    from python_refactor_mcp.models import Location as _Location
    from python_refactor_mcp.models import Position as _Position
    from python_refactor_mcp.models import Range as _Range

    target = tmp_path / "broken.py"
    target.write_text("def oops(:\n", encoding="utf-8")  # syntax error

    pyright = AsyncMock()
    pyright.get_references.return_value = [
        _Location(
            file_path=str(target),
            range=_Range(
                start=_Position(line=0, character=0),
                end=_Position(line=0, character=3),
            ),
        ),
    ]
    jedi = AsyncMock()
    jedi.get_references.return_value = []

    result = await analysis.find_type_users(pyright, jedi, str(target), 0, 0)

    assert result.total_count == 1
    assert result.sites[0].kind == "other"
    assert result.by_kind["other"] == 1


def _config(tmp_path: Path) -> ServerConfig:
    return ServerConfig(
        workspace_root=tmp_path,
        python_executable=tmp_path / ".venv" / "Scripts" / "python.exe",
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )


@pytest.mark.asyncio
async def test_get_diagnostics_file_paths_uses_one_sequential_batch_and_aborts_on_first_error() -> None:
    """file_paths keeps its documented fail-fast behaviour through the batch call."""
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [PyrightError("boom")]

    with pytest.raises(PyrightError, match="boom"):
        await analysis.get_diagnostics(pyright, file_paths=["/repo/a.py", "/repo/b.py"])

    pyright.get_diagnostics_with_hints_many.assert_awaited_once_with(["/repo/a.py", "/repo/b.py"], stop_on_error=True)
    pyright.get_diagnostics_with_hints.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_diagnostics_file_paths_merges_batch_results() -> None:
    pyright = AsyncMock()
    first = Diagnostic(
        file_path="/repo/a.py",
        range=Range(start=Position(line=1, character=0), end=Position(line=1, character=1)),
        severity="error",
        message="a",
        code=None,
    )
    second = first.model_copy(update={"file_path": "/repo/b.py", "message": "b"})
    pyright.get_diagnostics_with_hints_many.return_value = [[second], [first]]

    result = await analysis.get_diagnostics(pyright, file_paths=["/repo/b.py", "/repo/a.py"])

    assert [item.message for item in result] == ["a", "b"]


@pytest.mark.asyncio
async def test_get_workspace_diagnostics_scans_through_one_concurrent_batch(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [[]]

    await analysis.get_workspace_diagnostics(pyright, _config(tmp_path))

    pyright.get_diagnostics_with_hints_many.assert_awaited_once_with(
        [str((tmp_path / "a.py").resolve())], concurrency=10, close_opened=False
    )
    pyright.get_diagnostics_with_hints.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_workspace_diagnostics_propagates_cancellation(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await analysis.get_workspace_diagnostics(pyright, _config(tmp_path))


# ── Pathless get_diagnostics scans the workspace ──────────────────────


def _diag(path: Path, line: int, severity: str = "error", code: str | None = None, message: str = "m") -> Diagnostic:
    return Diagnostic(
        file_path=str(path),
        range=Range(start=Position(line=line, character=0), end=Position(line=line, character=1)),
        severity=severity,
        message=message,
        code=code,
    )


@pytest.mark.asyncio
async def test_pathless_get_diagnostics_scans_the_workspace_files_and_closes_what_it_opened(
    tmp_path: Path,
) -> None:
    first = tmp_path / "a.py"
    second = tmp_path / "pkg" / "b.py"
    second.parent.mkdir()
    first.write_text("x = 1\n", encoding="utf-8")
    second.write_text("y = 2\n", encoding="utf-8")
    excluded = tmp_path / ".venv" / "lib.py"
    excluded.parent.mkdir()
    excluded.write_text("z = 3\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [[_diag(first.resolve(), 3)], [_diag(second.resolve(), 1)]]

    result = await analysis.get_diagnostics(pyright, config=_config(tmp_path))

    assert [(item.file_path, item.range.start.line) for item in result] == [
        (str(first.resolve()), 3),
        (str(second.resolve()), 1),
    ]
    pyright.get_diagnostics_with_hints_many.assert_awaited_once_with(
        [str(first.resolve()), str(second.resolve())], concurrency=10, close_opened=True
    )
    pyright.get_diagnostics_with_hints.assert_not_awaited()


@pytest.mark.asyncio
async def test_pathless_get_diagnostics_applies_filters_and_limit(tmp_path: Path) -> None:
    source = tmp_path / "a.py"
    source.write_text("x = 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [[
        _diag(source.resolve(), 0, "error", "reportA"),
        _diag(source.resolve(), 1, "error", "reportB"),
        _diag(source.resolve(), 2, "warning", "reportA"),
    ]]

    errors = await analysis.get_diagnostics(
        pyright, severity_filter="error", suppress_codes=["reportA"], config=_config(tmp_path)
    )
    limited = await analysis.get_diagnostics(pyright, limit=2, config=_config(tmp_path))

    assert [item.code for item in errors] == ["reportB"]
    assert len(limited) == 2


@pytest.mark.asyncio
async def test_pathless_get_diagnostics_raises_when_any_file_fails_instead_of_returning_a_partial_list(
    tmp_path: Path,
) -> None:
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [
        [_diag((tmp_path / "a.py").resolve(), 0)],
        PyrightError("sensitive backend detail"),
        TimeoutError("late"),
    ]

    with pytest.raises(PyrightError, match=r"Diagnostics unavailable for 2 of 3 files") as raised:
        await analysis.get_diagnostics(pyright, config=_config(tmp_path))

    message = str(raised.value)
    assert "b.py (PyrightError)" in message
    assert "c.py (TimeoutError)" in message
    assert "sensitive" not in message


@pytest.mark.asyncio
async def test_pathless_get_diagnostics_propagates_cancellation(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await analysis.get_diagnostics(pyright, config=_config(tmp_path))


@pytest.mark.asyncio
async def test_pathless_get_diagnostics_of_an_empty_workspace_is_empty(tmp_path: Path) -> None:
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = []

    assert await analysis.get_diagnostics(pyright, config=_config(tmp_path)) == []


@pytest.mark.asyncio
async def test_pathless_get_diagnostics_needs_the_workspace_config() -> None:
    with pytest.raises(ValueError, match="config"):
        await analysis.get_diagnostics(AsyncMock())


@pytest.mark.asyncio
async def test_explicit_file_get_diagnostics_does_not_scan_or_close(tmp_path: Path) -> None:
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints.return_value = []

    await analysis.get_diagnostics(pyright, file_path=str(tmp_path / "a.py"))

    pyright.get_diagnostics_with_hints.assert_awaited_once_with(str(tmp_path / "a.py"))
    pyright.get_diagnostics_with_hints_many.assert_not_awaited()


@pytest.mark.asyncio
async def test_workspace_diagnostics_still_reports_failures_instead_of_raising(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints_many.return_value = [PyrightError("boom")]

    result = await analysis.get_workspace_diagnostics(pyright, _config(tmp_path))

    assert [(f.phase, f.error_type) for f in result.scan_failures] == [("diagnostics", "PyrightError")]
    pyright.get_diagnostics_with_hints_many.assert_awaited_once_with(
        [str((tmp_path / "a.py").resolve())], concurrency=10, close_opened=False
    )


@pytest.mark.asyncio
async def test_get_diagnostics_file_path_filters_and_sorts() -> None:
    """The single-file form keeps its case-sensitive filter, dedupe and sort (restored from the pre-ADR-0014 test)."""
    pyright = AsyncMock()
    pyright.get_diagnostics_with_hints.return_value = [
        Diagnostic(
            file_path="/repo/b.py",
            range=Range(start=Position(line=9, character=0), end=Position(line=9, character=1)),
            severity="warning",
            message="warn",
            code=None,
        ),
        Diagnostic(
            file_path="/repo/a.py",
            range=Range(start=Position(line=1, character=1), end=Position(line=1, character=3)),
            severity="warning",
            message="warn2",
            code=None,
        ),
        Diagnostic(
            file_path="/repo/a.py",
            range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
            severity="error",
            message="err",
            code=None,
        ),
    ]

    filtered = await analysis.get_diagnostics(pyright, file_path="/repo/a.py", severity_filter="warning")

    assert [(item.file_path, item.range.start.line) for item in filtered] == [
        ("/repo/a.py", 1),
        ("/repo/b.py", 9),
    ]
    pyright.get_diagnostics_with_hints.assert_awaited_once_with("/repo/a.py")
    pyright.get_diagnostics_with_hints_many.assert_not_awaited()
