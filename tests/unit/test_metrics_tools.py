"""Regression tests for partial-capable metrics and scanner results."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, call, patch

import pytest

from python_refactor_mcp.backends.pyright_lsp import PyrightLSPClient
from python_refactor_mcp.errors import PyrightError, ToolInputError
from python_refactor_mcp.models import Diagnostic, Location, Position, Range
from python_refactor_mcp.tools import metrics
from python_refactor_mcp.tools.metrics.security import security_scan
from python_refactor_mcp.tools.metrics.test_map import get_test_coverage_map
from tests.helpers import make_config


def _invalid_module(tmp_path: Path) -> Path:
    path = tmp_path / "invalid.py"
    path.write_text("def broken(:\n", encoding="utf-8")
    return path


def _assert_parse_failure(result: object, invalid: Path) -> None:
    failures = result.scan_failures  # type: ignore[attr-defined]
    assert result.files_scanned == 0  # type: ignore[attr-defined]
    assert len(failures) == 1
    assert failures[0].file_path == str(invalid.resolve())
    assert failures[0].phase == "read_or_parse"
    assert failures[0].error_type == "SyntaxError"


@pytest.mark.asyncio
async def test_security_scan_reports_unparseable_file(tmp_path: Path) -> None:
    invalid = _invalid_module(tmp_path)

    result = await security_scan(file_path=str(invalid))

    assert result.findings == []
    _assert_parse_failure(result, invalid)


@pytest.mark.asyncio
async def test_code_metrics_reports_unparseable_file(tmp_path: Path) -> None:
    invalid = _invalid_module(tmp_path)

    result = await metrics.code_metrics(str(invalid))

    assert result.functions == []
    _assert_parse_failure(result, invalid)


@pytest.mark.asyncio
async def test_type_coverage_reports_unparseable_file(tmp_path: Path) -> None:
    invalid = _invalid_module(tmp_path)

    result = await metrics.get_type_coverage(str(invalid))

    assert result.total_functions == 0
    assert (result.return_coverage_pct, result.param_coverage_pct) == (None, None)
    _assert_parse_failure(result, invalid)


@pytest.mark.asyncio
async def test_type_coverage_missing_file_does_not_headline_full_coverage(tmp_path: Path) -> None:
    missing = tmp_path / "missing.py"

    result = await metrics.get_type_coverage(str(missing))

    assert result.files_scanned == 0
    assert (result.return_coverage_pct, result.param_coverage_pct) == (None, None)
    assert [(f.file_path, f.error_type) for f in result.scan_failures] == [
        (str(missing.resolve()), "FileNotFoundError")
    ]


@pytest.mark.asyncio
async def test_type_coverage_percentages_cover_only_scanned_files(tmp_path: Path) -> None:
    annotated = tmp_path / "annotated.py"
    annotated.write_text("def f(x: int) -> int:\n    return x\n", encoding="utf-8")

    result = await metrics.get_type_coverage(
        str(annotated), file_paths=[str(annotated), str(tmp_path / "missing.py")]
    )

    assert result.files_scanned == 1
    assert (result.return_coverage_pct, result.param_coverage_pct) == (100.0, 100.0)
    assert len(result.scan_failures) == 1


@pytest.mark.asyncio
async def test_duplicate_scan_reports_unparseable_file(tmp_path: Path) -> None:
    invalid = _invalid_module(tmp_path)

    result = await metrics.find_duplicated_code(str(invalid))

    assert result.items == []
    _assert_parse_failure(result, invalid)


@pytest.mark.asyncio
async def test_layer_scan_reports_unparseable_file(tmp_path: Path) -> None:
    invalid = _invalid_module(tmp_path)

    result = await metrics.check_layer_violations(
        make_config(tmp_path), [["presentation"], ["domain"]], [str(invalid)]
    )

    assert result.items == []
    _assert_parse_failure(result, invalid)


@pytest.mark.asyncio
async def test_coupling_metrics_preserve_dependency_scan_failures(tmp_path: Path) -> None:
    invalid = _invalid_module(tmp_path)

    result = await metrics.get_coupling_metrics(make_config(tmp_path), file_paths=[str(invalid)])

    assert result.items == []
    _assert_parse_failure(result, invalid)


@pytest.mark.asyncio
async def test_test_coverage_map_reports_unparseable_file(tmp_path: Path) -> None:
    invalid = _invalid_module(tmp_path)

    pyright = AsyncMock()
    pyright.workspace_root = tmp_path

    result = await get_test_coverage_map(pyright, file_path=str(invalid))

    assert result.entries == []
    _assert_parse_failure(result, invalid)


@pytest.mark.asyncio
async def test_test_coverage_map_reports_reference_failure_without_false_uncovered_entry(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.py"
    source.write_text("def public_api():\n    return 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.workspace_root = tmp_path
    pyright.get_references.side_effect = PyrightError("sensitive backend detail")

    result = await get_test_coverage_map(pyright, file_path=str(source))

    assert result.entries == []
    assert result.files_scanned == 1
    assert len(result.scan_failures) == 1
    assert result.scan_failures[0].phase == "references"
    assert result.scan_failures[0].error_type == "PyrightError"
    assert "sensitive" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_test_coverage_map_propagates_programming_errors(tmp_path: Path) -> None:
    """A programming error in a reference lookup is raised, not recorded as a scan failure."""
    source = tmp_path / "source.py"
    source.write_text("def public_api():\n    return 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.workspace_root = tmp_path
    pyright.get_references.side_effect = TypeError("bug")

    with pytest.raises(TypeError, match="bug"):
        await get_test_coverage_map(pyright, file_path=str(source))


@pytest.mark.asyncio
async def test_unused_imports_use_per_file_fallback_and_report_parse_failures(tmp_path: Path) -> None:
    first = tmp_path / "first.py"
    first.write_text("import os\nimport xml.etree\n", encoding="utf-8")
    second = tmp_path / "second.py"
    second.write_text("import sys\n", encoding="utf-8")
    invalid = _invalid_module(tmp_path)
    pyright = AsyncMock()
    pyright.get_diagnostics_many.return_value = [
        [
            Diagnostic(
                file_path=str(first.resolve()),
                range=Range(
                    start=Position(line=0, character=7),
                    end=Position(line=0, character=9),
                ),
                severity="warning",
                message='"os" is not accessed',
                code="reportUnusedImport",
            )
        ],
        [],
    ]

    result = await metrics.find_unused_imports(
        pyright,
        str(first),
        [str(first), str(second), str(invalid)],
    )

    assert {item.name for item in result.items} == {"os", "xml", "sys"}
    assert result.files_scanned == 2
    assert len(result.scan_failures) == 1
    assert result.scan_failures[0].file_path == str(invalid.resolve())
    assert result.scan_failures[0].error_type == "SyntaxError"
    pyright.get_diagnostics_many.assert_awaited_once_with([str(first.resolve()), str(second.resolve())])
    pyright.get_diagnostics.assert_not_awaited()


@pytest.mark.asyncio
async def test_unused_imports_report_per_file_diagnostic_failure_and_keep_other_files(tmp_path: Path) -> None:
    failing = tmp_path / "failing.py"
    failing.write_text("import os\n", encoding="utf-8")
    fine = tmp_path / "fine.py"
    fine.write_text("import sys\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_many.return_value = [
        PyrightError("backend unavailable"),
        [
            Diagnostic(
                file_path=str(fine.resolve()),
                range=Range(start=Position(line=0, character=7), end=Position(line=0, character=10)),
                severity="warning",
                message='"sys" is not accessed',
                code="reportUnusedImport",
            )
        ],
    ]

    result = await metrics.find_unused_imports(pyright, str(failing), [str(failing), str(fine)])

    # "os" comes from the AST fallback of the file whose diagnostics failed; "sys" from Pyright.
    assert {item.name for item in result.items} == {"os", "sys"}
    assert [(f.file_path, f.phase, f.error_type) for f in result.scan_failures] == [
        (str(failing.resolve()), "diagnostics", "PyrightError")
    ]


@pytest.mark.asyncio
async def test_unused_imports_propagate_cancellation(tmp_path: Path) -> None:
    source = tmp_path / "source.py"
    source.write_text("import os\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.get_diagnostics_many.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await metrics.find_unused_imports(pyright, str(source))


def _layered_package(root: Path) -> Path:
    """Create ``pkg`` with a ``backends`` layer importing the higher ``tools`` layer."""
    pkg = root / "pkg"
    (pkg / "tools").mkdir(parents=True)
    (pkg / "backends").mkdir()
    for init in (pkg / "__init__.py", pkg / "tools" / "__init__.py", pkg / "backends" / "__init__.py"):
        init.write_text("", encoding="utf-8")
    (pkg / "tools" / "api.py").write_text("VALUE = 1\n", encoding="utf-8")
    (pkg / "backends" / "store.py").write_text(
        "import os, pkg.tools.api\nfrom ..tools import api\nfrom . import sibling\n",
        encoding="utf-8",
    )
    (pkg / "backends" / "sibling.py").write_text("", encoding="utf-8")
    return pkg


def _violation_keys(result: object) -> list[tuple[str, str, int, int, int]]:
    return sorted(
        (Path(v.source_module).name, v.target_module, v.source_layer, v.target_layer, v.import_line)
        for v in result.items  # type: ignore[attr-defined]
    )


@pytest.mark.asyncio
async def test_layer_dotted_patterns_match_component_patterns(tmp_path: Path) -> None:
    _layered_package(tmp_path)
    config = make_config(tmp_path)

    dotted = await metrics.check_layer_violations(config, [["pkg.tools"], ["pkg.backends"]])
    component = await metrics.check_layer_violations(config, [["tools"], ["backends"]])

    expected = [
        ("store.py", "pkg.tools", 1, 0, 1),
        ("store.py", "pkg.tools.api", 1, 0, 0),
    ]
    assert _violation_keys(dotted) == expected
    assert _violation_keys(component) == expected
    assert dotted.unmatched_layer_patterns == []
    assert component.unmatched_layer_patterns == []


@pytest.mark.asyncio
async def test_layer_dotted_patterns_honour_src_layout(tmp_path: Path) -> None:
    _layered_package(tmp_path / "src")

    result = await metrics.check_layer_violations(
        make_config(tmp_path), [["pkg.tools"], ["pkg.backends"]]
    )

    assert _violation_keys(result) == [
        ("store.py", "pkg.tools", 1, 0, 1),
        ("store.py", "pkg.tools.api", 1, 0, 0),
    ]


@pytest.mark.asyncio
async def test_layer_import_checks_every_alias(tmp_path: Path) -> None:
    _layered_package(tmp_path)
    store = tmp_path / "pkg" / "backends" / "store.py"
    store.write_text("import pkg.tools.api, os\n", encoding="utf-8")

    result = await metrics.check_layer_violations(
        make_config(tmp_path), [["tools"], ["backends"]], [str(store)]
    )

    assert _violation_keys(result) == [("store.py", "pkg.tools.api", 1, 0, 0)]


@pytest.mark.asyncio
async def test_layer_reports_patterns_matching_no_scanned_module(tmp_path: Path) -> None:
    _layered_package(tmp_path)

    result = await metrics.check_layer_violations(
        make_config(tmp_path), [["pkg.tools", "pkg.web"], ["pkg.backends"], ["domain"]]
    )

    assert result.unmatched_layer_patterns == ["pkg.web", "domain"]


@pytest.mark.asyncio
async def test_code_metrics_ranks_by_cyclomatic_and_caps_after_aggregates(tmp_path: Path) -> None:
    module = tmp_path / "ranked.py"
    module.write_text(
        "def flat():\n"
        "    return 1\n"
        "\n"
        "def branchy(a, b):\n"
        "    if a:\n"
        "        return 1\n"
        "    if b:\n"
        "        return 2\n"
        "    return 3\n"
        "\n"
        "def one_branch(a):\n"
        "    if a:\n"
        "        return 1\n"
        "    return 2\n",
        encoding="utf-8",
    )

    full = await metrics.code_metrics(str(module))
    capped = await metrics.code_metrics(str(module), limit=2)

    assert [f.name for f in full.functions] == ["branchy", "one_branch", "flat"]
    assert full.truncated is False
    assert [f.name for f in capped.functions] == ["branchy", "one_branch"]
    assert capped.truncated is True
    assert capped.total_functions == 3
    assert capped.max_cyclomatic == 3
    assert capped.avg_cyclomatic == full.avg_cyclomatic == 2.0


@pytest.mark.asyncio
async def test_module_dependencies_cap_edges_but_keep_full_graph(tmp_path: Path) -> None:
    _layered_package(tmp_path)
    config = make_config(tmp_path)

    full = await metrics.get_module_dependencies(config)
    capped = await metrics.get_module_dependencies(config, limit=1)

    assert full.total_dependencies == len(full.dependencies) > 1
    assert full.truncated is False
    assert capped.dependencies == full.dependencies[:1]
    assert capped.total_dependencies == full.total_dependencies
    assert capped.truncated is True
    assert capped.modules == full.modules
    assert capped.circular_dependencies == full.circular_dependencies


@pytest.mark.asyncio
async def test_package_init_relative_imports_resolve_against_that_package(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "pkg"
    (pkg / "sub").mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .helper import value\nfrom . import sibling\n", encoding="utf-8")
    (pkg / "helper.py").write_text("value = 1\n", encoding="utf-8")
    (pkg / "sibling.py").write_text("", encoding="utf-8")
    (pkg / "sub" / "__init__.py").write_text("from ..helper import value\nfrom .leaf import x\n", encoding="utf-8")
    (pkg / "sub" / "leaf.py").write_text("x = 1\n", encoding="utf-8")
    config = make_config(tmp_path)
    root = (tmp_path / "src").resolve()

    graph = await metrics.get_module_dependencies(config)
    coupling = await metrics.get_coupling_metrics(config)
    layers = await metrics.check_layer_violations(config, [["pkg.helper", "pkg.sub.leaf"], ["pkg.sub"]])

    edges = sorted(
        (Path(dep.source).relative_to(root).as_posix(), Path(dep.target).relative_to(root).as_posix())
        for dep in graph.dependencies
    )
    assert edges == [
        ("pkg/__init__.py", "pkg/helper.py"),
        ("pkg/__init__.py", "pkg/sibling.py"),
        ("pkg/sub/__init__.py", "pkg/helper.py"),
        ("pkg/sub/__init__.py", "pkg/sub/leaf.py"),
    ]
    efferent = {Path(item.module).relative_to(root).as_posix(): item.efferent_coupling for item in coupling.items}
    assert efferent["pkg/__init__.py"] == 2
    assert efferent["pkg/sub/__init__.py"] == 2
    # The layer tool shares the same resolver: ``pkg.sub`` resolves ``..helper`` to ``pkg.helper``.
    assert _violation_keys(layers) == [
        ("__init__.py", "pkg.helper", 1, 0, 0),
        ("__init__.py", "pkg.sub.leaf", 1, 0, 1),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -1])
async def test_metrics_limits_reject_non_positive_values(tmp_path: Path, limit: int) -> None:
    module = tmp_path / "m.py"
    module.write_text("def f():\n    return 1\n", encoding="utf-8")

    with pytest.raises(ToolInputError, match="limit"):
        await metrics.code_metrics(str(module), limit=limit)
    with pytest.raises(ToolInputError, match="limit"):
        await metrics.get_module_dependencies(make_config(tmp_path), limit=limit)


def _reference(path: Path) -> Location:
    return Location(
        file_path=str(path),
        range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
    )


@pytest.mark.asyncio
async def test_test_coverage_map_classifies_references_by_workspace_relative_test_paths(tmp_path: Path) -> None:
    """latest.py is not a test; tests/ directory modules and test_*.py names are."""
    workspace = tmp_path / "tests" / "proj"
    source = workspace / "src" / "api.py"
    source.parent.mkdir(parents=True)
    source.write_text("def public_api():\n    return 1\n\ndef other_api():\n    return 2\n", encoding="utf-8")
    refs = [
        workspace / "src" / "latest.py",
        workspace / "src" / "user.py",
        workspace / "tests" / "helpers.py",
        workspace / "src" / "test_api.py",
    ]
    pyright = AsyncMock()
    pyright.workspace_root = workspace
    pyright.get_references.return_value = [_reference(path) for path in refs]

    with patch.object(type(tmp_path), "resolve", autospec=True, side_effect=type(tmp_path).resolve) as resolve:
        result = await get_test_coverage_map(pyright, file_path=str(source))
        root_resolves = resolve.call_args_list.count(call(workspace))

    expected_refs = sorted([str(workspace / "tests" / "helpers.py"), str(workspace / "src" / "test_api.py")])
    assert [(entry.symbol_name, entry.test_references, entry.covered) for entry in result.entries] == [
        ("public_api", expected_refs, True),
        ("other_api", expected_refs, True),
    ]
    assert result.covered_count == result.total_symbols == 2
    assert root_resolves == 1


@pytest.mark.asyncio
async def test_test_coverage_map_without_test_references_is_uncovered(tmp_path: Path) -> None:
    """References from non-test modules, even under an ancestor tests/ dir, leave the symbol uncovered."""
    workspace = tmp_path / "tests" / "proj"
    source = workspace / "api.py"
    source.parent.mkdir(parents=True)
    source.write_text("def public_api():\n    return 1\n", encoding="utf-8")
    pyright = AsyncMock()
    pyright.workspace_root = workspace
    pyright.get_references.return_value = [_reference(workspace / "latest.py")]

    result = await get_test_coverage_map(pyright, file_path=str(source))

    assert result.entries[0].test_references == []
    assert result.entries[0].covered is False


def test_pyright_client_exposes_workspace_root(tmp_path: Path) -> None:
    """The read tools derive the workspace root from the backend client."""
    assert PyrightLSPClient(make_config(tmp_path)).workspace_root == tmp_path
