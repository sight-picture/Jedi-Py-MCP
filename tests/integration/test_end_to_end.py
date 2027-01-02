"""Integration tests for MCP tool behavior through stdio transport."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from mcp.client.session import ClientSession
from mcp.types import CallToolResult, TextContent

from python_refactor_mcp.backends.pyright_lsp import PyrightLSPClient
from python_refactor_mcp.config import discover_config
from python_refactor_mcp.models import RefactorResult
from python_refactor_mcp.util.shared import attach_post_apply_diagnostics


def _unwrap_result_payload(payload: object) -> object:
    """Normalize list-returning tool payloads wrapped as {'result': ...}."""
    if isinstance(payload, dict) and "result" in payload:
        return payload["result"]
    return payload


def _assert_data_or_unsupported(result: CallToolResult) -> None:
    """Assert an LSP-feature tool returned real data or an explicit LSP_UNSUPPORTED error.

    A bare empty list is the silent-false-negative shape this guards against.
    """
    if result.is_error is True:
        text = " ".join(
            block.text for block in result.content if isinstance(block, TextContent)
        )
        assert "[LSP_UNSUPPORTED]" in text, text
        return
    payload = _unwrap_result_payload(result.structured_content)
    assert isinstance(payload, list)
    assert payload, "expected a non-empty payload or an [LSP_UNSUPPORTED] error"


def _find_position(file_path: Path, token: str) -> tuple[int, int]:
    """Find the first line and column index for a token in a source file."""
    lines = file_path.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        position = line.find(token)
        if position >= 0:
            return index, position
    raise AssertionError(f"Token {token!r} not found in {file_path}")


def _assert_refactor_preview_payload(payload: object) -> None:
    """Assert preview-mode refactor responses follow the shared contract."""
    assert isinstance(payload, dict)
    assert isinstance(payload.get("edits"), list)
    assert isinstance(payload.get("files_affected"), list)
    assert isinstance(payload.get("description"), str)
    assert payload.get("applied") is False


@pytest.mark.asyncio
async def test_find_references_returns_locations(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure find_references returns locations for class usages."""
    models_path = sample_workspace / "src" / "models.py"
    line, character = _find_position(models_path, "User")

    result = await mcp_session.call_tool(
        "find_references",
        {
            "file_path": str(models_path),
            "line": line,
            "character": character,
            "include_declaration": True,
        },
    )

    assert result.is_error is not True
    payload = result.structured_content
    assert isinstance(payload, dict)
    assert payload.get("total_count", 0) >= 2


@pytest.mark.asyncio
async def test_get_type_info_returns_non_empty_type(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure get_type_info reports a concrete type for a variable."""
    service_path = sample_workspace / "src" / "service.py"
    line, character = _find_position(service_path, "current_user")

    result = await mcp_session.call_tool(
        "get_type_info",
        {
            "file_path": str(service_path),
            "line": line,
            "character": character,
        },
    )

    assert result.is_error is not True
    payload = result.structured_content
    assert isinstance(payload, dict)
    type_string = str(payload.get("type_string", "")).strip()
    assert type_string != ""


@pytest.mark.asyncio
async def test_get_diagnostics_reports_intentional_error(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure diagnostics include the intentional type mismatch in service.py."""
    service_path = sample_workspace / "src" / "service.py"

    result = await mcp_session.call_tool("get_diagnostics", {"file_path": str(service_path)})

    assert result.is_error is not True
    payload = _unwrap_result_payload(result.structured_content)
    assert isinstance(payload, list)
    assert any("bad" in str(item.get("message", "")) or "int" in str(item.get("message", "")) for item in payload)


@pytest.mark.asyncio
async def test_rename_symbol_returns_edits_without_applying(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure rename_symbol apply=False returns edits and does not write files."""
    service_path = sample_workspace / "src" / "service.py"
    line, character = _find_position(service_path, "current_user")
    before = service_path.read_text(encoding="utf-8")

    result = await mcp_session.call_tool(
        "rename_symbol",
        {
            "file_path": str(service_path),
            "line": line,
            "character": character,
            "new_name": "active_user",
            "apply": False,
        },
    )

    assert result.is_error is not True
    payload = result.structured_content
    assert isinstance(payload, dict)
    assert payload.get("applied") is False
    assert len(payload.get("edits", [])) >= 1
    after = service_path.read_text(encoding="utf-8")
    assert before == after


@pytest.mark.asyncio
async def test_rename_symbol_apply_writes_file(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure rename_symbol apply=True writes edits to disk."""
    service_path = sample_workspace / "src" / "service.py"
    line, character = _find_position(service_path, "current_user")

    result = await mcp_session.call_tool(
        "rename_symbol",
        {
            "file_path": str(service_path),
            "line": line,
            "character": character,
            "new_name": "active_user",
            "apply": True,
        },
    )

    assert result.is_error is not True
    payload = result.structured_content
    assert isinstance(payload, dict)
    assert payload.get("applied") is True
    updated = service_path.read_text(encoding="utf-8")
    assert "active_user" in updated


@pytest.mark.asyncio
@pytest.mark.parametrize("mcp_session", ["analysis"], indirect=True)
async def test_find_constructors_finds_call_sites(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure find_constructors reports constructor invocations."""
    models_path = sample_workspace / "src" / "models.py"

    result = await mcp_session.call_tool(
        "find_constructors",
        {
            "class_name": "User",
            "file_path": str(models_path),
        },
    )

    assert result.is_error is not True
    payload = _unwrap_result_payload(result.structured_content)
    assert isinstance(payload, dict)
    assert len(payload["items"]) >= 1
    assert payload["total_count"] >= len(payload["items"])
    assert payload["files_scanned"] >= 1
    assert payload["scan_failures"] == []


@pytest.mark.asyncio
async def test_rename_symbol_applies_and_returns_validation(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure rename_symbol performs end-to-end rename with validation."""
    service_path = sample_workspace / "src" / "service.py"
    line, character = _find_position(service_path, "invoice")

    result = await mcp_session.call_tool(
        "rename_symbol",
        {
            "file_path": str(service_path),
            "line": line,
            "character": character,
            "new_name": "invoice_record",
            "apply": True,
        },
    )

    assert result.is_error is not True
    payload = result.structured_content
    assert isinstance(payload, dict)
    assert payload.get("applied") is True
    updated = service_path.read_text(encoding="utf-8")
    assert "invoice_record" in updated


@pytest.mark.asyncio
async def test_get_type_info_returns_type_metadata(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure get_type_info returns non-empty type metadata."""
    service_path = sample_workspace / "src" / "service.py"
    line, character = _find_position(service_path, "current_user")

    result = await mcp_session.call_tool(
        "get_type_info",
        {
            "file_path": str(service_path),
            "line": line,
            "character": character,
        },
    )

    assert result.is_error is not True
    payload = result.structured_content
    assert isinstance(payload, dict)
    assert str(payload.get("type_string", "")).strip() != ""


@pytest.mark.asyncio
async def test_get_symbol_outline_returns_items(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure symbol outline returns items for a Python file."""
    models_path = sample_workspace / "src" / "models.py"

    result = await mcp_session.call_tool(
        "get_symbol_outline",
        {
            "file_path": str(models_path),
        },
    )

    assert result.is_error is not True
    payload = _unwrap_result_payload(result.structured_content)
    assert isinstance(payload, dict)
    assert any(str(item.get("name", "")) == "User" for item in payload["items"])
    assert payload["truncated"] is False
    assert payload["returned_nodes"] == payload["total_nodes"] >= 1


@pytest.mark.asyncio
async def test_search_symbols_finds_workspace_symbols(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure workspace symbol search returns matching symbols."""
    result = await mcp_session.call_tool(
        "search_symbols",
        {
            "query": "User",
            "root_path": str(sample_workspace),
        },
    )

    assert result.is_error is not True
    payload = _unwrap_result_payload(result.structured_content)
    assert isinstance(payload, dict)
    assert any("User" in str(item.get("name", "")) for item in payload["items"])
    assert payload["total_count"] >= 1
    assert payload["backend_failures"] == []


@pytest.mark.asyncio
async def test_path_less_call_is_ambiguous_until_a_path_selects_the_prewarmed_root(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """The positional pre-warm root is not a default: a path-less call fails until a path or root_path selects it."""
    before = await mcp_session.call_tool("search_symbols", {"query": "User"})
    assert before.is_error is True
    text = " ".join(block.text for block in before.content if isinstance(block, TextContent))
    assert "[AMBIGUOUS_WORKSPACE]" in text
    assert "pre-warmed, not selected" in text
    assert "root_path" in text

    selecting = await mcp_session.call_tool(
        "get_diagnostics", {"file_path": str(sample_workspace / "src" / "service.py")}
    )
    assert selecting.is_error is not True

    after = await mcp_session.call_tool("search_symbols", {"query": "User"})
    assert after.is_error is not True


@pytest.mark.asyncio
async def test_get_workspace_diagnostics_returns_summary(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure workspace diagnostic summary includes the intentionally broken file."""
    service_path = sample_workspace / "src" / "service.py"
    first = await mcp_session.call_tool("get_workspace_diagnostics", {"directory": str(sample_workspace)})
    assert first.is_error is not True
    payload = first.structured_content
    assert isinstance(payload, dict)
    assert payload["scan_failures"] == []
    assert payload["total_count"] == 1
    assert Path(payload["items"][0]["file_path"]) == service_path
    assert payload["items"][0]["error_count"] == 1

    repeated = await mcp_session.call_tool("get_workspace_diagnostics", {"directory": str(sample_workspace)})
    assert repeated.is_error is not True
    assert repeated.structured_content == payload


@pytest.mark.asyncio
async def test_first_pathless_get_diagnostics_reports_workspace_diagnostics(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """The first path-less call in a fresh session analyzes the workspace instead of answering from a push cache."""
    service_path = sample_workspace / "src" / "service.py"

    first = await mcp_session.call_tool("get_diagnostics", {"root_path": str(sample_workspace)})

    assert first.is_error is not True, first.content
    items = _unwrap_result_payload(first.structured_content)
    assert isinstance(items, list)
    assert [(Path(item["file_path"]), item["code"]) for item in items] == [(service_path, "reportAssignmentType")]

    repeated = await mcp_session.call_tool("get_diagnostics", {"root_path": str(sample_workspace)})
    assert repeated.structured_content == first.structured_content  # scan-opened documents were closed, not accumulated


@pytest.mark.asyncio
async def test_applied_edit_replaces_prior_diagnostics(
    sample_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.environ.get("RUN_MCP_INTEGRATION") != "1":
        pytest.skip("Run the MCP integration gate to start a real Pyright server.")
    monkeypatch.setenv(
        "PYRIGHT_REQUEST_TIMEOUT_SECONDS",
        os.environ.get("PYRIGHT_REQUEST_TIMEOUT_SECONDS", "30"),
    )
    service_path = sample_workspace / "src" / "service.py"
    config = discover_config(sample_workspace)
    config.python_executable = Path(sys.executable)
    backend = PyrightLSPClient(config)
    await backend.start()
    try:
        original = service_path.read_text(encoding="utf-8")
        before = await backend.get_diagnostics(str(service_path))
        assert [item.code for item in before] == ["reportAssignmentType"]
        service_path.write_text(original.replace('= "bad"', "= 1"), encoding="utf-8")

        result = RefactorResult(
            edits=[],
            description="Fix assignment",
            applied=True,
            files_affected=[str(service_path)],
        )
        assert (await attach_post_apply_diagnostics(backend, result)).diagnostics_after == []

        service_path.write_text(original, encoding="utf-8")
        restored = await backend.get_diagnostics(str(service_path))
        assert [item.code for item in restored] == ["reportAssignmentType"]

        await backend.restart_server()
        after_restart = await backend.get_diagnostics(str(service_path))
        assert [item.code for item in after_restart] == ["reportAssignmentType"]
    finally:
        await backend.shutdown()


@pytest.mark.asyncio
async def test_prepare_rename_returns_class_identifier_range(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure prepare_rename returns the identifier range and placeholder for a class name."""
    models_path = sample_workspace / "src" / "models.py"
    line, character = _find_position(models_path, "class User")
    character += len("class ")

    prepared = await mcp_session.call_tool(
        "prepare_rename",
        {
            "file_path": str(models_path),
            "line": line,
            "character": character + 1,
        },
    )

    assert prepared.is_error is not True
    payload = _unwrap_result_payload(prepared.structured_content)
    assert isinstance(payload, dict), f"prepare_rename returned no range: {payload!r}"
    assert payload["placeholder"] == "User"
    assert payload["range"] == {
        "start": {"line": line, "character": character},
        "end": {"line": line, "character": character + len("User")},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("mcp_session", ["analysis"], indirect=True)
async def test_navigation_additions_return_locations(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure declaration and type-definition navigation tools return structured location lists."""
    models_path = sample_workspace / "src" / "models.py"
    line, character = _find_position(models_path, "User")

    declaration = await mcp_session.call_tool(
        "get_declaration",
        {"file_path": str(models_path), "line": line, "character": character},
    )
    type_definition = await mcp_session.call_tool(
        "get_type_definition",
        {"file_path": str(models_path), "line": line, "character": character},
    )

    assert declaration.is_error is not True
    assert type_definition.is_error is not True
    decl_payload = _unwrap_result_payload(declaration.structured_content)
    type_payload = _unwrap_result_payload(type_definition.structured_content)
    assert isinstance(decl_payload, list)
    assert isinstance(type_payload, list)


@pytest.mark.asyncio
@pytest.mark.parametrize("mcp_session", ["analysis"], indirect=True)
async def test_document_highlights_and_folding_ranges(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure highlights cover every use of the queried local and each function folds."""
    service_path = sample_workspace / "src" / "service.py"
    line, character = _find_position(service_path, "current_user")
    source_lines = service_path.read_text(encoding="utf-8").splitlines()
    expected_highlights = {
        (index, column, index, column + len("current_user"))
        for index, text in enumerate(source_lines)
        if (column := text.find("current_user")) >= 0
    }
    function_def_lines = [index for index, text in enumerate(source_lines) if text.startswith("def ")]

    highlights = await mcp_session.call_tool(
        "get_document_highlights",
        {"file_path": str(service_path), "line": line, "character": character},
    )
    folding = await mcp_session.call_tool(
        "get_folding_ranges",
        {"file_path": str(service_path)},
    )

    assert highlights.is_error is not True
    assert folding.is_error is not True
    highlight_payload = _unwrap_result_payload(highlights.structured_content)
    folding_payload = _unwrap_result_payload(folding.structured_content)
    assert isinstance(highlight_payload, list)
    assert isinstance(folding_payload, list)

    # The definition and its one use, nothing else in the file.
    assert len(expected_highlights) == 2
    highlighted = {
        (
            item["range"]["start"]["line"],
            item["range"]["start"]["character"],
            item["range"]["end"]["line"],
            item["range"]["end"]["character"],
        )
        for item in highlight_payload
    }
    assert highlighted == expected_highlights

    # Every multi-line function body folds from its def line.
    assert len(function_def_lines) == 3
    folded = {(item["start_line"], item["end_line"]) for item in folding_payload}
    for def_line in function_def_lines:
        assert any(start == def_line and end > def_line for start, end in folded), (def_line, folded)


@pytest.mark.asyncio
@pytest.mark.parametrize("mcp_session", ["analysis"], indirect=True)
async def test_inlay_and_semantic_tokens(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure inlay hints and semantic tokens return data or an explicit unsupported error."""
    service_path = sample_workspace / "src" / "service.py"

    inlay = await mcp_session.call_tool(
        "get_inlay_hints",
        {"file_path": str(service_path)},
    )
    semantic = await mcp_session.call_tool(
        "get_semantic_tokens",
        {"file_path": str(service_path)},
    )

    _assert_data_or_unsupported(inlay)
    _assert_data_or_unsupported(semantic)


@pytest.mark.asyncio
@pytest.mark.parametrize("mcp_session", ["analysis"], indirect=True)
async def test_get_signature_help_returns_nullable_payload(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure get_signature_help returns a nullable signature payload."""
    service_path = sample_workspace / "src" / "service.py"
    line, character = _find_position(service_path, "User(")
    character += len("User(")

    result = await mcp_session.call_tool(
        "get_signature_help",
        {"file_path": str(service_path), "line": line, "character": character},
    )

    assert result.is_error is not True
    payload = result.structured_content
    assert payload is None or isinstance(payload, dict)


@pytest.mark.asyncio
@pytest.mark.parametrize("mcp_session", ["analysis"], indirect=True)
async def test_get_documentation_returns_structured_payload(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure get_documentation returns a structured result for a known symbol."""
    models_path = sample_workspace / "src" / "models.py"
    line, character = _find_position(models_path, "User")

    result = await mcp_session.call_tool(
        "get_documentation",
        {"file_path": str(models_path), "line": line, "character": character},
    )

    assert result.is_error is not True
    payload = result.structured_content
    assert isinstance(payload, dict)
    assert isinstance(payload.get("entries", []), list)


@pytest.mark.asyncio
@pytest.mark.parametrize("mcp_session", ["analysis"], indirect=True)
async def test_type_hierarchy_and_selection_range_tools(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure newly added navigation helpers return structured payloads."""
    hierarchy_path = sample_workspace / "src" / "hierarchy.py"
    hierarchy_path.write_text(
        "class Base:\n"
        "    pass\n\n"
        "class Child(Base):\n"
        "    pass\n",
        encoding="utf-8",
    )
    line, character = _find_position(hierarchy_path, "Child")

    type_result = await mcp_session.call_tool(
        "type_hierarchy",
        {
            "file_path": str(hierarchy_path),
            "line": line,
            "character": character,
            "direction": "both",
            "depth": 2,
        },
    )
    selection_result = await mcp_session.call_tool(
        "selection_range",
        {
            "file_path": str(hierarchy_path),
            "positions": [{"line": line, "character": character}],
        },
    )

    if type_result.is_error is True:
        # The pinned Pyright does not implement type hierarchy; the tool must say so.
        text = " ".join(
            block.text for block in type_result.content if isinstance(block, TextContent)
        )
        assert "[LSP_UNSUPPORTED]" in text, text
    else:
        type_payload = type_result.structured_content
        assert isinstance(type_payload, dict)
    _assert_data_or_unsupported(selection_result)


@pytest.mark.asyncio
async def test_new_refactoring_tools_preview_mode(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure newly exposed rope-backed refactors run in preview mode."""
    target = sample_workspace / "src" / "refactor_targets.py"
    target.write_text(
        "class Widget:\n"
        "    def __init__(self, value: int):\n"
        "        self.value = value\n\n"
        "    def compute(self, amount: int) -> int:\n"
        "        local_value = amount + self.value\n"
        "        return local_value\n\n"
        "def compute_total(price: float, tax: float) -> float:\n"
        "    total = price + tax\n"
        "    return total\n",
        encoding="utf-8",
    )

    compute_line, compute_char = _find_position(target, "compute_total")
    method_line, method_char = _find_position(target, "compute(self")
    local_line, local_char = _find_position(target, "local_value")
    class_line, class_char = _find_position(target, "Widget")

    change_signature = await mcp_session.call_tool(
        "change_signature",
        {
            "file_path": str(target),
            "line": compute_line,
            "character": compute_char,
            "operations": [{"op": "add", "index": 2, "name": "discount", "default": "0.0"}],
            "apply": False,
        },
    )
    restructure = await mcp_session.call_tool(
        "restructure",
        {
            "pattern": "${a} + ${b}",
            "goal": "${b} + ${a}",
            "file_path": str(target),
            "apply": False,
        },
    )
    use_function = await mcp_session.call_tool(
        "use_function",
        {"file_path": str(target), "line": compute_line, "character": compute_char, "apply": False},
    )
    introduce_factory = await mcp_session.call_tool(
        "introduce_factory",
        {"file_path": str(target), "line": class_line, "character": class_char, "apply": False},
    )
    local_to_field = await mcp_session.call_tool(
        "local_to_field",
        {"file_path": str(target), "line": local_line, "character": local_char, "apply": False},
    )
    method_object = await mcp_session.call_tool(
        "method_object",
        {
            "file_path": str(target),
            "line": method_line,
            "character": method_char,
            "classname": "ComputeMethodObject",
            "apply": False,
        },
    )

    assert change_signature.is_error is not True
    assert restructure.is_error is not True
    assert use_function.is_error is not True
    assert introduce_factory.is_error is not True
    assert local_to_field.is_error is not True
    assert method_object.is_error is not True

    for response in (
        change_signature,
        restructure,
        use_function,
        introduce_factory,
        local_to_field,
        method_object,
    ):
        _assert_refactor_preview_payload(response.structured_content)


@pytest.mark.asyncio
async def test_convert_to_typeddict_uses_live_pyright_types(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure the MCP path turns real Pyright hovers into a compilable preview."""
    target = sample_workspace / "src" / "typed_dict_target.py"
    source = (
        "def make_payload(name: str, active: bool) -> dict[str, object]:\n"
        '    return {"name": name, "active": active}\n'
    )
    target.write_text(source, encoding="utf-8")

    result = await mcp_session.call_tool(
        "convert_to_typeddict",
        {
            "file_path": str(target),
            "function_name": "make_payload",
            "typed_dict_name": "Payload",
            "apply": False,
        },
    )

    assert result.is_error is not True
    payload = result.structured_content
    _assert_refactor_preview_payload(payload)
    assert isinstance(payload, dict)
    edits = payload["edits"]
    assert isinstance(edits, list) and len(edits) == 1
    converted = edits[0]["new_text"]
    assert "class Payload(TypedDict):" in converted
    assert "name: str" in converted
    assert "active: bool" in converted
    assert "def make_payload(name: str, active: bool) -> Payload:" in converted
    compile(converted, str(target), "exec")
    assert target.read_text(encoding="utf-8") == source


@pytest.mark.asyncio
async def test_module_to_package_preview_mode(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure module_to_package preview returns structured non-error output."""
    module_path = sample_workspace / "src" / "module_to_convert.py"
    module_path.write_text(
        "VALUE = 1\n",
        encoding="utf-8",
    )

    result = await mcp_session.call_tool(
        "module_to_package",
        {"file_path": str(module_path), "apply": False},
    )

    assert result.is_error is not True
    _assert_refactor_preview_payload(result.structured_content)


@pytest.mark.asyncio
async def test_failure_paths_return_tool_errors(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure invalid requests return MCP tool errors rather than hard crashes."""
    service_path = sample_workspace / "src" / "service.py"

    bad_direction = await mcp_session.call_tool(
        "call_hierarchy",
        {
            "file_path": str(service_path),
            "line": 0,
            "character": 0,
            "direction": "invalid",
            "depth": 1,
        },
    )
    missing_file = await mcp_session.call_tool(
        "organize_imports",
        {"file_path": str(sample_workspace / "src" / "missing.py"), "apply": False},
    )

    assert bad_direction.is_error is True
    assert missing_file.is_error is True


# ── PR 3-A: Integration smoke tests for introduce_parameter and encapsulate_field ──


@pytest.mark.asyncio
async def test_introduce_parameter_preview_mode(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure introduce_parameter returns a valid preview payload."""
    service_path = sample_workspace / "src" / "service.py"
    line, character = _find_position(service_path, "12.5")

    result = await mcp_session.call_tool(
        "introduce_parameter",
        {
            "file_path": str(service_path),
            "line": line,
            "character": character,
            "parameter_name": "amount",
            "default_value": "12.5",
            "apply": False,
        },
    )

    assert result.is_error is not True
    _assert_refactor_preview_payload(result.structured_content)


@pytest.mark.asyncio
async def test_encapsulate_field_preview_mode(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure encapsulate_field returns a valid preview payload."""
    models_path = sample_workspace / "src" / "models.py"
    line, character = _find_position(models_path, "encapsulate_me")

    result = await mcp_session.call_tool(
        "encapsulate_field",
        {
            "file_path": str(models_path),
            "line": line,
            "character": character,
            "apply": False,
        },
    )

    assert result.is_error is not True
    _assert_refactor_preview_payload(result.structured_content)


# ── PR 3-B: Failure-path integration scenarios ──


@pytest.mark.asyncio
async def test_rename_at_invalid_position_returns_error(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure rename at a non-symbol position returns an error."""
    service_path = sample_workspace / "src" / "service.py"

    result = await mcp_session.call_tool(
        "rename_symbol",
        {
            "file_path": str(service_path),
            "line": 0,
            "character": 0,
            "new_name": "new_name",
            "apply": False,
        },
    )

    assert result.is_error is True


@pytest.mark.asyncio
async def test_argument_default_inliner_removes_default_and_validates_index(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """The preview drops the default; a negative or default-less index is a visible input error."""
    target = sample_workspace / "src" / "inline_default_target.py"
    target.write_text(
        "def scale(a: int, b: int = 2) -> int:\n    return a * b\n\n\nscale(1)\n",
        encoding="utf-8",
    )
    line, character = _find_position(target, "scale")

    preview = await mcp_session.call_tool(
        "argument_default_inliner",
        {"file_path": str(target), "line": line, "character": character, "index": 1},
    )
    assert preview.is_error is not True, preview.content
    payload = _unwrap_result_payload(preview.structured_content)
    assert isinstance(payload, dict)
    new_text = next(edit["new_text"] for edit in payload["edits"])
    assert "def scale(a: int, b: int) -> int:" in new_text
    assert "scale(1, 2)" in new_text

    negative = await mcp_session.call_tool(
        "argument_default_inliner",
        {"file_path": str(target), "line": line, "character": character, "index": -1},
    )
    no_default = await mcp_session.call_tool(
        "argument_default_inliner",
        {"file_path": str(target), "line": line, "character": character, "index": 0},
    )
    for failed in (negative, no_default):
        assert failed.is_error is True
        text = " ".join(block.text for block in failed.content if isinstance(block, TextContent))
        assert "index" in text, text
    no_default_text = " ".join(
        block.text for block in no_default.content if isinstance(block, TextContent)
    )
    assert "[INVALID_INPUT]" in no_default_text, no_default_text


@pytest.mark.asyncio
async def test_extract_method_invalid_range_returns_error(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure extract_method with invalid range returns an error."""
    service_path = sample_workspace / "src" / "service.py"

    result = await mcp_session.call_tool(
        "extract_method",
        {
            "file_path": str(service_path),
            "start_line": 5,
            "start_character": 0,
            "end_line": 2,
            "end_character": 0,
            "method_name": "new_method",
            "apply": False,
        },
    )

    assert result.is_error is True


@pytest.mark.asyncio
async def test_find_references_nonexistent_file_returns_error(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure find_references for a nonexistent file returns an error."""
    result = await mcp_session.call_tool(
        "find_references",
        {
            "file_path": str(sample_workspace / "nonexistent.py"),
            "line": 0,
            "character": 0,
        },
    )

    assert result.is_error is True


@pytest.mark.asyncio
async def test_format_code_preview_returns_refactor_payload(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ensure format_code returns a standard RefactorResult preview over real ruff."""
    target = sample_workspace / "src" / "needs_format.py"
    target.write_text("x=1\ny    =2\n", encoding="utf-8")

    result = await mcp_session.call_tool(
        "format_code",
        {"file_path": str(target), "apply": False},
    )

    assert result.is_error is False
    payload = _unwrap_result_payload(result.structured_content)
    _assert_refactor_preview_payload(payload)
    assert isinstance(payload, dict)
    assert payload["files_affected"] == [str(target)]
    # ruff should not have written the file in preview mode.
    assert target.read_text(encoding="utf-8") == "x=1\ny    =2\n"


@pytest.mark.asyncio
async def test_create_type_stubs_writes_real_stubs_and_rejects_unknown_imports(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Run the real Pyright CLI: stubs land under <workspace>/typings; bad names error.

    Stubs the stdlib ``json`` package: the fixture workspace has no venv, so its detected
    interpreter varies by machine and only stdlib imports resolve deterministically.
    """
    result = await mcp_session.call_tool(
        "create_type_stubs", {"package_name": "json", "root_path": str(sample_workspace)}
    )

    assert result.is_error is False, result.content
    payload = result.structured_content
    assert isinstance(payload, dict)
    stub_root = (sample_workspace / "typings").resolve()
    assert Path(payload["output_dir"]) == stub_root
    files = [Path(item) for item in payload["files"]]
    assert files, "expected created .pyi paths"
    assert all(path.suffix == ".pyi" and path.is_file() for path in files)
    assert all(path.is_relative_to(stub_root / "json") for path in files)

    unknown = await mcp_session.call_tool(
        "create_type_stubs", {"package_name": "no_such_pkg_xyz", "root_path": str(sample_workspace)}
    )
    garbage = await mcp_session.call_tool(
        "create_type_stubs", {"package_name": "not an identifier!!", "root_path": str(sample_workspace)}
    )
    for failed in (unknown, garbage):
        assert failed.is_error is True
        text = " ".join(block.text for block in failed.content if isinstance(block, TextContent))
        assert "[INVALID_INPUT]" in text, text
        assert "package_name" in text, text


@pytest.mark.asyncio
async def test_get_diagnostics_applies_pyright_ignore_comment_semantics(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Ignore-comment suppression is Pyright's: pin its real behavior end to end."""
    cases = sample_workspace / "src" / "ignore_cases.py"
    cases.write_text(
        "# pyright: reportUnnecessaryTypeIgnoreComment=true\n"
        'string_text: int = "x"; s = "# type: ignore"\n'
        'wrong_rule: int = "x"  # pyright: ignore[reportNoSuchRuleAtAll]\n'
        'plain_ignore: int = "x"  # type: ignore\n'
        "unnecessary = 1  # type: ignore\n",
        encoding="utf-8",
    )
    file_top = sample_workspace / "src" / "ignore_file_top.py"
    file_top.write_text('# type: ignore\ntop_level: int = "x"\n', encoding="utf-8")
    file_top_control = sample_workspace / "src" / "ignore_file_top_control.py"
    file_top_control.write_text('top_level: int = "x"\n', encoding="utf-8")

    async def reported(path: Path) -> list[tuple[int, object]]:
        result = await mcp_session.call_tool("get_diagnostics", {"file_path": str(path)})
        assert result.is_error is not True
        payload = _unwrap_result_payload(result.structured_content)
        assert isinstance(payload, list)
        return [(item["range"]["start"]["line"], item.get("code")) for item in payload]

    by_line: dict[int, list[object]] = {}
    for line, code in await reported(cases):
        by_line.setdefault(line, []).append(code)

    assert "reportAssignmentType" in by_line.get(1, []), "ignore text inside a string must not suppress"
    assert "reportAssignmentType" in by_line.get(2, []), "an ignore for another rule must not suppress"
    assert 3 not in by_line, "a plain type: ignore suppresses the line"
    assert "reportUnnecessaryTypeIgnoreComment" in by_line.get(4, []), "unnecessary ignore surfaces on its comment line"
    assert [code for _, code in await reported(file_top_control)] == ["reportAssignmentType"], (
        "control: the same content without the file-top comment reports the error"
    )
    assert await reported(file_top) == [], "a file-top type: ignore is handled by Pyright"


@pytest.mark.asyncio
async def test_diagnostics_see_dependency_edited_on_disk(
    sample_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An open dependency edited outside the server is reflected in its unchanged importer."""
    if os.environ.get("RUN_MCP_INTEGRATION") != "1":
        pytest.skip("Run the MCP integration gate to start a real Pyright server.")
    monkeypatch.setenv(
        "PYRIGHT_REQUEST_TIMEOUT_SECONDS",
        os.environ.get("PYRIGHT_REQUEST_TIMEOUT_SECONDS", "30"),
    )
    dependency = sample_workspace / "src" / "fresh_dep.py"
    importer = sample_workspace / "src" / "fresh_user.py"
    dependency.write_text("def make() -> int:\n    return 1\n", encoding="utf-8")
    importer.write_text(
        "from src.fresh_dep import make\n\n\ndef use() -> int:\n    value: int = make()\n    return value\n",
        encoding="utf-8",
    )
    config = discover_config(sample_workspace)
    config.python_executable = Path(sys.executable)
    backend = PyrightLSPClient(config)
    await backend.start()
    try:
        assert await backend.get_diagnostics(str(dependency)) == []
        assert await backend.get_diagnostics(str(importer)) == []

        dependency.write_text('def make() -> str:\n    return "x"\n', encoding="utf-8")

        after_edit = await backend.get_diagnostics(str(importer))
        assert [item.code for item in after_edit] == ["reportAssignmentType"]

        dependency.write_text("def make() -> int:\n    return 1\n", encoding="utf-8")
        batch = await backend.get_diagnostics_many([str(importer)])
        assert batch == [[]]
    finally:
        await backend.shutdown()


@pytest.mark.asyncio
async def test_dead_code_detection_reports_an_unused_local_by_default(
    mcp_session: ClientSession,
    sample_workspace: Path,
) -> None:
    """Unused locals appear in both dead code and default diagnostics without Pyright configuration."""
    path = sample_workspace / "src" / "unused_local.py"
    path.write_text(
        "import os\n\n\ndef compute(ignored: int) -> int:\n    leftover = 1\n    return 2\n",
        encoding="utf-8",
    )

    dead = await mcp_session.call_tool("dead_code_detection", {"file_path": str(path)})
    diagnostics = await mcp_session.call_tool("get_diagnostics", {"file_path": str(path)})

    assert dead.is_error is not True, dead.content
    payload = dead.structured_content
    assert isinstance(payload, dict)
    from_diagnostics = [item for item in payload["items"] if item["reason"] == "unused diagnostic"]
    assert [(item["name"], item["kind"]) for item in from_diagnostics] == [("leftover", "variable")]
    assert diagnostics.is_error is not True, diagnostics.content
    hints = _unwrap_result_payload(diagnostics.structured_content)
    assert isinstance(hints, list) and hints
    assert all(item["severity"] == "hint" for item in hints)
    assert any(item["range"]["start"]["line"] == 4 and "leftover" in item["message"] for item in hints)

    filtered = await mcp_session.call_tool("get_diagnostics", {"file_path": str(path), "severity_filter": "hint"})
    assert filtered.is_error is not True, filtered.content
    assert _unwrap_result_payload(filtered.structured_content) == hints

    summary = await mcp_session.call_tool("get_workspace_diagnostics", {"file_paths": [str(path)]})
    assert summary.is_error is not True, summary.content
    counts = summary.structured_content
    assert isinstance(counts, dict) and counts["total_count"] == 1
    assert counts["scan_failures"] == []
    (row,) = counts["items"]
    assert Path(row["file_path"]) == path
    assert row["hint_count"] == row["total_count"] == len(hints)
