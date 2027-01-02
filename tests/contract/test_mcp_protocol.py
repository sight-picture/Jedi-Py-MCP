"""MCP protocol contract tests.

Verify that the server exposes correct capabilities, tool metadata,
annotations, and schema shapes per the MCP specification.
"""

from __future__ import annotations

import re
from typing import Any, cast

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from python_refactor_mcp import server, tool_runtime
from python_refactor_mcp.config import TOOL_PROFILES, ToolProfile
from python_refactor_mcp.tool_params import PARAM_DESCRIPTIONS
from python_refactor_mcp.tool_registry import (
    MAX_TOOLS_PER_PROFILE,
    TOOL_RECORDS,
    build_tools,
    tool_names_for_profile,
)
from python_refactor_mcp.tool_runtime import IDENTIFIER_PARAMS, PATH_PARAMS


def _profile_server(profile: ToolProfile) -> MCPServer:
    return MCPServer(
        f"Python Refactor contract ({profile})",
        tools=build_tools(profile),
    )


async def _profile_tools(profile: ToolProfile) -> list[Any]:
    return await _profile_server(profile).list_tools()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", TOOL_PROFILES)
async def test_tool_profile_count_within_budget(profile: ToolProfile) -> None:
    """Each advertised surface retains headroom under the reliability budget."""
    tools = await _profile_tools(profile)
    assert len(tools) < MAX_TOOLS_PER_PROFILE, (
        f"Tool profile {profile!r} has {len(tools)} tools; budget is {MAX_TOOLS_PER_PROFILE}"
    )


@pytest.mark.asyncio
async def test_tool_profiles_cover_complete_catalog() -> None:
    """Every registered tool remains accessible through at least one profile."""
    all_records = TOOL_RECORDS
    catalog = {record.func.__name__ for record in all_records}
    advertised: set[str] = set()
    for profile in TOOL_PROFILES:
        advertised.update(tool.name for tool in await _profile_tools(profile))
    assert len(catalog) == 109
    assert advertised == catalog


def test_profile_policy_counts_are_explicit() -> None:
    """Profile composition changes require an intentional contract update."""
    counts = {
        profile: len(tool_names_for_profile(profile))
        for profile in TOOL_PROFILES
    }
    assert counts == {"analysis": 57, "refactoring": 76}


# (profile, surface, tool name) triples where prose legitimately matches a hidden
# tool name. Kept explicit and empty so any new off-profile citation fails loudly.
_OFF_PROFILE_PROSE_ALLOWLIST: frozenset[tuple[str, str, str]] = frozenset()

# Tools that write immediately with no apply parameter must say so.
_IMMEDIATE_WRITE_TOOLS = (
    "create_type_stubs",
    "restart_server",
    "undo_refactoring",
    "redo_refactoring",
    "commit_change_stack",
    "refactor_transaction",
)


def _cited_hidden_tools(text: str, hidden: set[str]) -> set[str]:
    return {name for name in hidden if re.search(rf"\b{re.escape(name)}\b", text)}


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", TOOL_PROFILES)
async def test_profile_surface_cites_only_advertised_tools(profile: ToolProfile) -> None:
    """Descriptions and server instructions never name a tool the profile hides."""
    catalog = {record.func.__name__ for record in TOOL_RECORDS}
    tools = await _profile_tools(profile)
    advertised = frozenset(tool.name for tool in tools)
    hidden = catalog - advertised
    assert hidden, "each profile must hide at least one tool for this gate to be meaningful"

    leaks = {
        (profile, tool.name, name)
        for tool in tools
        for name in _cited_hidden_tools(tool.description or "", hidden)
    }
    instructions = server.build_server_instructions(profile, advertised)
    leaks |= {(profile, "instructions", name) for name in _cited_hidden_tools(instructions, hidden)}

    assert leaks <= _OFF_PROFILE_PROSE_ALLOWLIST, f"off-profile tool citations: {sorted(leaks)}"
    assert "All refactoring tools default to preview" not in instructions


@pytest.mark.asyncio
async def test_immediate_write_tools_state_no_preview() -> None:
    """Tools without an apply parameter tell the caller they act immediately."""
    tools: dict[str, Any] = {}
    for profile in TOOL_PROFILES:
        tools.update({tool.name: tool for tool in await _profile_tools(profile)})
    for name in _IMMEDIATE_WRITE_TOOLS:
        assert "apply" not in tools[name].input_schema.get("properties", {}), name
        assert "no preview" in (tools[name].description or ""), f"{name} must state it skips preview"


@pytest.mark.asyncio
async def test_history_descriptions_warn_undo_can_skip_standalone_edits() -> None:
    warning = "Ordinary text-only edits applied outside a change stack are not recorded"
    for profile in TOOL_PROFILES:
        descriptions = {tool.name: tool.description for tool in await _profile_tools(profile)}
        assert warning in descriptions["get_refactoring_history"], profile
        if profile == "refactoring":
            undo = descriptions["undo_refactoring"]
            assert warning in undo
            assert "revert an earlier recorded operation" in undo


@pytest.mark.asyncio
async def test_inline_parameter_description_states_call_site_and_signature_contract() -> None:
    tools = await _profile_tools("refactoring")
    description = next(tool.description for tool in tools if tool.name == "inline_parameter")
    assert description
    assert "call sites that omit the argument" in description
    assert "keeps the parameter and its default in the signature" in description


def test_profile_policy_rejects_unknown_profile() -> None:
    """Programmatic callers cannot bypass fail-closed config validation."""
    with pytest.raises(ValueError, match="Unknown tool profile"):
        tool_names_for_profile(cast("ToolProfile", "unknown"))


@pytest.mark.asyncio
async def test_all_tools_have_annotations() -> None:
    """Every tool must have explicit MCP read-only and destructive annotations."""
    tools = await server.build_server().list_tools()
    for tool in tools:
        assert tool.annotations is not None, f"Tool '{tool.name}' is missing annotations"
        assert tool.annotations.read_only_hint is not None, f"Tool '{tool.name}' missing read_only_hint"
        assert tool.annotations.destructive_hint is not None, f"Tool '{tool.name}' missing destructive_hint"
        assert tool.annotations.open_world_hint is not None, f"Tool '{tool.name}' missing open_world_hint"


@pytest.mark.asyncio
async def test_readonly_tools_are_idempotent() -> None:
    """Read-only tools should be marked idempotent."""
    tools = await server.build_server().list_tools()
    for tool in tools:
        if tool.annotations and tool.annotations.read_only_hint:
            assert tool.annotations.idempotent_hint is True, (
                f"Read-only tool '{tool.name}' should have idempotent_hint=True"
            )


@pytest.mark.asyncio
async def test_destructive_tools_have_apply_parameter() -> None:
    """Destructive and additive tools should have an 'apply' parameter defaulting to False."""
    tools = await server.build_server().list_tools()
    # Tools that are destructive or additive (readOnly=False)
    # Tools without apply: preview-only, queries, or history/stack operations that act immediately.
    skip_tools = {
        "prepare_rename", "diff_preview", "create_type_stubs", "autoimport_search",
        "restart_server", "undo_refactoring", "redo_refactoring",
        "begin_change_stack", "commit_change_stack", "rollback_change_stack",
        # Atomic multi-tool transaction: commits all steps under one change-stack
        # or rolls back — an immediately-acting stack operation, no preview/apply split.
        "refactor_transaction",
    }
    for tool in tools:
        if tool.annotations and not tool.annotations.read_only_hint and tool.name not in skip_tools:
            props = tool.input_schema.get("properties", {})
            assert "apply" in props, f"Non-readonly tool '{tool.name}' should have 'apply' parameter"


@pytest.mark.asyncio
async def test_workspace_scale_tools_advertise_default_bounds() -> None:
    """Workspace-scale tools advertise bounded defaults and a truncated/count output contract."""
    tools: dict[str, Any] = {}
    for profile in TOOL_PROFILES:
        tools.update({tool.name: tool for tool in await _profile_tools(profile)})
    expected_defaults = {
        "search_symbols": ("limit", 200),
        "dead_code_detection": ("limit", 200),
        "code_metrics": ("limit", 200),
        "get_module_dependencies": ("limit", 500),
    }
    for name, (param, default) in expected_defaults.items():
        props = tools[name].input_schema.get("properties", {})
        assert props[param].get("default") == default, f"{name}.{param} default drifted"
        output_props = (tools[name].output_schema or {}).get("properties", {})
        assert "truncated" in output_props, f"{name} output must expose truncated"

    outline = tools["get_symbol_outline"]
    assert "max_nodes" in outline.input_schema.get("properties", {})
    outline_output = (outline.output_schema or {}).get("properties", {})
    assert {"items", "total_count", "offset", "truncated", "total_nodes", "returned_nodes"} <= set(outline_output)
    assert "total_dependencies" in (tools["get_module_dependencies"].output_schema or {}).get("properties", {})


@pytest.mark.asyncio
async def test_no_ctx_in_schemas() -> None:
    """The internal ctx parameter must never appear in tool schemas."""
    tools = await server.build_server().list_tools()
    for tool in tools:
        props = tool.input_schema.get("properties", {})
        assert "ctx" not in props, f"Tool '{tool.name}' exposes internal 'ctx' parameter"


@pytest.mark.asyncio
async def test_tool_descriptions_are_workflow_oriented() -> None:
    """Tool descriptions should be longer than 50 chars and mention related tools."""
    tools = await server.build_server().list_tools()
    short_description_tools = []
    for tool in tools:
        desc = tool.description or ""
        if len(desc) < 50:
            short_description_tools.append(tool.name)
    assert not short_description_tools, (
        f"These tools have descriptions under 50 chars (should be workflow-oriented): {short_description_tools}"
    )


@pytest.mark.asyncio
async def test_server_has_version() -> None:
    """Server should expose its version matching the package version."""
    assert server.build_server().name == "Python Refactor"
    assert server.build_server().version == server.__version__


@pytest.mark.asyncio
async def test_annotation_variants_exist() -> None:
    """Server should use all three annotation variants: READONLY, DESTRUCTIVE, ADDITIVE."""
    tools = await server.build_server().list_tools()
    annotations = [t.annotations for t in tools if t.annotations is not None]
    assert any(a.read_only_hint for a in annotations), "No tools use READONLY annotations"
    assert any(a.destructive_hint for a in annotations), "No tools use DESTRUCTIVE annotations"
    assert any(
        not a.read_only_hint and not a.destructive_hint for a in annotations
    ), "No tools use ADDITIVE annotations"


def _tools_using(mode: tool_runtime.WorkspaceUse) -> set[str]:
    """Names of the registered tools whose boundary resolves *mode*."""
    return {record.func.__name__ for record in TOOL_RECORDS if record.workspace is mode}


def test_workspace_modes_are_explicit() -> None:
    """Only diff_preview resolves a root alone and only server_status needs no workspace; the rest resolve backends."""
    assert _tools_using(tool_runtime.WorkspaceUse.ROOT_ONLY) == {"diff_preview"}
    assert _tools_using(tool_runtime.WorkspaceUse.NONE) == {"server_status"}


# Tools with no required selecting path that accept ``root_path`` to name their workspace
# (bl-0056). A new path-less tool must either take ``root_path`` or be added here deliberately.
# ``root_path`` only ever selects a workspace (ADR 0012).
_ROOT_PATH_SELECTOR_TOOLS = frozenset(
    {
        "autoimport_search",
        "begin_change_stack",
        "check_layer_violations",
        "commit_change_stack",
        "create_type_stubs",
        "find_constructors",
        "find_unused_imports",
        "fix_circular_imports",
        "fix_module_names",
        "get_coupling_metrics",
        "get_diagnostics",
        "get_module_dependencies",
        "get_refactoring_history",
        "get_test_coverage_map",
        "list_environments",
        "project_search",
        "intent_search",
        "redo_refactoring",
        "restart_server",
        "restructure",
        "rollback_change_stack",
        "search_symbols",
        "security_autofix",
        "security_scan",
        "structural_replace",
        "structural_search",
        "undo_refactoring",
    }
)
# The four tools that scan a directory take it as ``directory``: it scopes the scan and also
# selects the workspace containing it (ADR 0012). They do not take ``root_path``.
_DIRECTORY_SCAN_TOOLS = frozenset(
    {"dead_code_detection", "get_symbol_outline", "get_workspace_diagnostics", "unused_symbol_sweep"}
)
_LIST_SELECTORS = ("edits", "symbols", "steps")


@pytest.mark.asyncio
async def test_every_tool_without_a_required_selecting_path_accepts_root_path() -> None:
    """Derived from the live schemas: no tool can be called with no way to name its workspace.

    A tool with a required scalar path selector names its workspace through it. One whose
    only required selector is a list must reject an empty list (``minItems``) or resolve
    no backends (ROOT_ONLY); every other tool except the workspace-less ones takes ``root_path``.
    """
    workspace_less = _tools_using(tool_runtime.WorkspaceUse.NONE)
    root_only = _tools_using(tool_runtime.WorkspaceUse.ROOT_ONLY)
    scalar_selectors = set(PATH_PARAMS)
    needing_root_path: set[str] = set()
    needing_directory: set[str] = set()
    for name, (tool, _mcp) in (await _tools_by_name()).items():
        schema = tool.input_schema
        required = set(schema.get("required", []))
        if required & scalar_selectors or name in workspace_less:
            continue
        properties = schema.get("properties", {})
        required_lists = required & set(_LIST_SELECTORS)
        if required_lists:
            for list_param in required_lists:
                assert name in root_only or properties[list_param].get("minItems", 0) >= 1, (
                    f"{name}.{list_param} accepts an empty list, which selects no workspace and has no root_path"
                )
            continue
        if name in _DIRECTORY_SCAN_TOOLS:
            needing_directory.add(name)
            assert "directory" in properties, f"{name} has no required selecting path and no directory"
            assert "root_path" not in properties, f"{name} must not accept root_path (ADR 0012)"
            continue
        needing_root_path.add(name)
        assert "root_path" in properties, f"{name} has no required selecting path and no root_path"
        assert "directory" not in properties, f"{name} takes root_path; directory is reserved for the scan tools"
    assert needing_root_path == _ROOT_PATH_SELECTOR_TOOLS
    assert needing_directory == _DIRECTORY_SCAN_TOOLS
    assert "root_path" not in (await _tools_by_name())["server_status"][0].input_schema.get("properties", {})


@pytest.mark.asyncio
async def test_test_impact_select_rejects_an_empty_symbol_list() -> None:
    """An empty ``symbols`` list selects no workspace (and the tool has no root_path), so it is invalid input."""
    _, mcp = (await _tools_by_name())["test_impact_select"]
    with pytest.raises(ToolError, match=r"symbols[\s\S]*at least 1 item"):
        await mcp.call_tool("test_impact_select", {"symbols": []})


@pytest.mark.asyncio
async def test_path_params_are_validated() -> None:
    """All known path parameter names should be in the validation tuple.

    Order matters: source/subject paths must come before destination paths so
    that move/copy tools anchor workspace resolution on the source, not the
    destination.
    """
    path_params = PATH_PARAMS
    expected_members = {
        "file_path",
        "source_file",
        "stub_file",
        "destination_file",
        "root_path",
        "directory",
        "source_path",
        "destination_package",
    }
    assert expected_members == set(path_params)
    # Source/subject paths must precede destination paths.
    for src in ("file_path", "source_file", "source_path"):
        for dst in ("destination_file", "destination_package"):
            assert path_params.index(src) < path_params.index(dst), (
                f"{src!r} must come before {dst!r} in PATH_PARAMS"
            )


@pytest.mark.asyncio
async def test_identifier_params_are_validated() -> None:
    """All known identifier parameter names should be in the validation tuple."""
    expected = {
        "base_class_name",
        "class_name",
        "classname",
        "collaborator_attribute",
        "destination_attr",
        "factory_name",
        "function_name",
        "method_name",
        "new_class_name",
        "new_name",
        "parameter_name",
        "protocol_name",
        "symbol_name",
        "variable_name",
    }
    assert expected == set(IDENTIFIER_PARAMS)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", TOOL_PROFILES)
async def test_parameterized_tools_describe_parameters(profile: ToolProfile) -> None:
    """Every parameterized tool advertises at least one described parameter."""
    tools = await _profile_tools(profile)
    parameterized = [tool for tool in tools if tool.input_schema.get("properties")]
    assert parameterized, "expected parameterized tools in every profile"
    undescribed = sorted(
        tool.name
        for tool in parameterized
        if not any(prop.get("description") for prop in tool.input_schema["properties"].values())
    )
    assert not undescribed, f"tools without any described parameter: {undescribed}"


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", TOOL_PROFILES)
async def test_shared_parameter_names_carry_descriptions(profile: ToolProfile) -> None:
    """A parameter named after a shared description key is always described."""
    tools = await _profile_tools(profile)
    missing = sorted(
        (tool.name, name)
        for tool in tools
        for name, prop in tool.input_schema.get("properties", {}).items()
        if name in PARAM_DESCRIPTIONS and not prop.get("description")
    )
    assert not missing, f"shared parameters missing a description: {missing}"


async def _tools_by_name() -> dict[str, tuple[Any, MCPServer]]:
    """Return every advertised tool across all profiles with the server that registered it."""
    found: dict[str, tuple[Any, MCPServer]] = {}
    for profile in TOOL_PROFILES:
        mcp = _profile_server(profile)
        for tool in await mcp.list_tools():
            found.setdefault(tool.name, (tool, mcp))
    return found


def _non_null_branch(prop: dict[str, Any]) -> dict[str, Any]:
    """Return the non-null schema of an optional ``anyOf`` property, or the property itself."""
    branches = [branch for branch in prop.get("anyOf", []) if branch.get("type") != "null"]
    return branches[0] if len(branches) == 1 else prop


_POSITION_PARAMS = frozenset({"line", "character", "start_line", "start_character", "end_line", "end_character"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "param", "expected"),
    [
        ("call_hierarchy", "direction", ["callers", "callees", "both"]),
        ("type_hierarchy", "direction", ["supertypes", "subtypes", "both"]),
        ("get_diagnostics", "severity_filter", ["error", "warning", "information", "hint"]),
        ("docstring_sync", "style", ["auto", "google", "numpy", "sphinx"]),
        ("generate_code", "kind", ["class", "function", "variable", "module", "package"]),
        ("structural_search", "language", ["python"]),
    ],
)
async def test_closed_set_params_advertise_enum(tool_name: str, param: str, expected: list[str]) -> None:
    """Closed-set parameters advertise their allowed values in the input schema."""
    tools = await _tools_by_name()
    schema = _non_null_branch(tools[tool_name][0].input_schema["properties"][param])
    allowed = schema["enum"] if "enum" in schema else [schema["const"]]
    assert allowed == expected


@pytest.mark.asyncio
async def test_signature_operation_op_advertises_enum() -> None:
    """change_signature operations advertise the closed op set through ``$defs``."""
    tools = await _tools_by_name()
    op_schema = tools["change_signature"][0].input_schema["$defs"]["SignatureOperation"]["properties"]["op"]
    assert op_schema["enum"] == ["add", "remove", "reorder", "inline_default", "normalize", "rename"]


@pytest.mark.asyncio
async def test_position_params_advertise_minimum_zero() -> None:
    """Every 0-based position parameter advertises and enforces ``minimum: 0``."""
    tools = await _tools_by_name()
    positions = [
        (name, param, _non_null_branch(prop))
        for name, (tool, _) in tools.items()
        for param, prop in tool.input_schema.get("properties", {}).items()
        if param in _POSITION_PARAMS
    ]
    assert positions, "expected tools with position parameters"
    missing = sorted((name, param) for name, param, schema in positions if schema.get("minimum") != 0)
    assert not missing, f"position parameters without minimum 0: {missing}"


_BOUNDED_PARAM_MINIMUMS: dict[str, int] = {
    "limit": 1,
    "offset": 0,
    "depth": 1,
    "max_items": 1,
    "max_nodes": 1,
    "count": 1,
}


@pytest.mark.asyncio
async def test_numeric_bound_params_advertise_minimum() -> None:
    """Every numeric bound parameter advertises its schema ``minimum`` on every tool that takes it."""
    tools = await _tools_by_name()
    bounded = [
        (name, param, _non_null_branch(prop))
        for name, (tool, _) in tools.items()
        for param, prop in tool.input_schema.get("properties", {}).items()
        if param in _BOUNDED_PARAM_MINIMUMS
    ]
    assert {param for _, param, _ in bounded} == set(_BOUNDED_PARAM_MINIMUMS)
    wrong = sorted(
        (name, param, schema.get("minimum"))
        for name, param, schema in bounded
        if schema.get("minimum") != _BOUNDED_PARAM_MINIMUMS[param]
    )
    assert not wrong, f"bounded parameters with a missing or wrong minimum: {wrong}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "arguments", "param", "minimum"),
    [
        ("undo_refactoring", {"count": -1}, "count", 1),
        ("redo_refactoring", {"count": 0}, "count", 1),
        ("get_semantic_tokens", {"file_path": "C:/workspace/module.py", "limit": -1}, "limit", 1),
        ("dead_code_detection", {"offset": -1}, "offset", 0),
        ("get_symbol_outline", {"max_nodes": 0}, "max_nodes", 1),
    ],
)
async def test_out_of_range_bound_is_rejected_naming_the_parameter(
    tool_name: str, arguments: dict[str, Any], param: str, minimum: int
) -> None:
    """An out-of-range numeric bound fails argument validation, naming the parameter, before any backend runs."""
    tools = await _tools_by_name()
    _, mcp = tools[tool_name]
    with pytest.raises(ToolError, match=rf"{param}[\s\S]*Input should be greater than or equal to {minimum}"):
        await mcp.call_tool(tool_name, arguments)


@pytest.mark.asyncio
async def test_out_of_set_direction_is_rejected_naming_the_parameter() -> None:
    """An out-of-set value fails argument validation and the error names the parameter."""
    tools = await _tools_by_name()
    _, mcp = tools["call_hierarchy"]
    with pytest.raises(ToolError, match=r"direction[\s\S]*Input should be 'callers', 'callees' or 'both'"):
        await mcp.call_tool(
            "call_hierarchy",
            {"file_path": "C:/workspace/module.py", "line": 0, "character": 0, "direction": "up"},
        )


# Parameters whose schema is a map (``additionalProperties`` is a value schema):
# their keys are caller data, not field names, so they cannot be closed.
_MAP_PARAMS = frozenset({"target_modules", "checks"})


def _open_object_schemas(schema: Any, path: str) -> list[str]:
    """Return the paths of object schemas that do not declare ``additionalProperties: false``."""
    found: list[str] = []
    if isinstance(schema, dict):
        node = cast(dict[str, Any], schema)
        is_object = node.get("type") == "object" or "properties" in node
        if is_object and node.get("additionalProperties") is not False:
            found.append(path)
        for key, value in node.items():
            if key == "properties":
                for name, prop in cast(dict[str, Any], value).items():
                    if name not in _MAP_PARAMS:
                        found.extend(_open_object_schemas(prop, f"{path}.{name}"))
            else:
                found.extend(_open_object_schemas(value, f"{path}/{key}"))
    elif isinstance(schema, list):
        for index, item in enumerate(cast(list[Any], schema)):
            found.extend(_open_object_schemas(item, f"{path}[{index}]"))
    return found


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", TOOL_PROFILES)
async def test_every_input_object_schema_forbids_unknown_keys(profile: ToolProfile) -> None:
    """Every input object schema, ``$defs`` included, advertises ``additionalProperties: false``."""
    tools = await _profile_tools(profile)
    open_schemas = [path for tool in tools for path in _open_object_schemas(tool.input_schema, tool.name)]
    assert not open_schemas, f"input object schemas accepting unknown keys: {open_schemas}"


@pytest.mark.asyncio
async def test_live_server_forbids_unknown_keys() -> None:
    """The module-level server is built through the same forbid path as the profile servers."""
    tools = await server.build_server().list_tools()
    assert tools
    assert all(tool.input_schema.get("additionalProperties") is False for tool in tools)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "arguments", "key"),
    [
        ("find_references", {"file_path": "C:/workspace/module.py", "line": 0, "character": 0, "bogus": 1}, "bogus"),
        (
            "refactor_transaction",
            {
                "steps": [
                    {
                        "tool": "rename_symbol",
                        "args": {
                            "file_path": "C:/workspace/module.py",
                            "line": 0,
                            "character": 0,
                            "new_name": "x",
                            "new_nmae": "y",
                        },
                    }
                ]
            },
            "new_nmae",
        ),
        (
            "refactor_transaction",
            {
                "steps": [
                    {
                        "tool": "inline_variable",
                        "args": {"file_path": "C:/workspace/module.py", "line": 0, "character": 0},
                        "apply": True,
                    }
                ]
            },
            "apply",
        ),
        (
            "diff_preview",
            {
                "edits": [
                    {
                        "file_path": "C:/workspace/module.py",
                        "range": {"start": {"line": 0, "character": 0, "col": 1}, "end": {"line": 0, "character": 0}},
                        "new_text": "",
                    }
                ]
            },
            "col",
        ),
    ],
)
async def test_unknown_argument_key_is_rejected_naming_the_key(
    tool_name: str, arguments: dict[str, Any], key: str
) -> None:
    """An unknown top-level or nested key fails argument validation, naming the key, before any backend runs."""
    tools = await _tools_by_name()
    _, mcp = tools[tool_name]
    with pytest.raises(ToolError, match=rf"{key}[\s\S]*Extra inputs are not permitted"):
        await mcp.call_tool(tool_name, arguments)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", sorted(_DIRECTORY_SCAN_TOOLS))
async def test_scan_tools_describe_directory_and_have_no_root_path(tool_name: str) -> None:
    """``directory`` is the scan scope that also selects its workspace; ``root_path`` is not a property here."""
    tool, _mcp = (await _tools_by_name())[tool_name]
    properties = tool.input_schema["properties"]
    assert "root_path" not in properties
    description = properties["directory"]["description"]
    assert "scan" in description
    assert "selects the workspace" in description


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", sorted(_DIRECTORY_SCAN_TOOLS))
@pytest.mark.parametrize("extra", [{}, {"directory": "C:/workspace"}])
async def test_scan_tools_reject_root_path_naming_the_migration(tool_name: str, extra: dict[str, Any]) -> None:
    """The superseded ``root_path`` fails validation naming ``directory`` and ADR 0012, even beside ``directory``.

    It is raised inside the SDK arg model, so the text carries no ``[CODE]`` prefix.
    """
    _, mcp = (await _tools_by_name())[tool_name]
    with pytest.raises(ToolError, match=r"'root_path' is not accepted by .*renamed to 'directory' \(ADR 0012\)"):
        await mcp.call_tool(tool_name, {"root_path": "C:/workspace", **extra})


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", sorted(_DIRECTORY_SCAN_TOOLS))
async def test_scan_tools_accept_directory_through_argument_validation(tool_name: str) -> None:
    """``directory`` passes argument validation; a relative one is then refused by the boundary naming it."""
    _, mcp = (await _tools_by_name())[tool_name]
    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool(tool_name, {"directory": "relative/dir"})
    assert "Extra inputs are not permitted" not in str(excinfo.value)
    assert "parameter: directory" in str(excinfo.value)
