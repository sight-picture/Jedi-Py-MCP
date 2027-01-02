# Python Refactor Domain Reference
<!-- purpose: Domain reference — 109-tool catalog, bounded profiles, workflows, key models for python-refactor-mcp. -->

Purpose: compact entry point for the Python refactor MCP domain.

## Core Files

- `src/python_refactor_mcp/server.py` — MCP app lifecycle and complete registration assembly
- `src/python_refactor_mcp/tool_registry.py` — profile policy, reliability budget, and declarative tool catalog
- `src/python_refactor_mcp/tool_runtime.py` — request-scoped backend lookup, parameter validation, and error boundary
- `src/python_refactor_mcp/config.py` — runtime config discovery
- `src/python_refactor_mcp/models.py` — shared Pydantic response models
- `src/python_refactor_mcp/backends/pyright_lsp.py` — Pyright LSP backend
- `src/python_refactor_mcp/backends/jedi_backend.py` — Jedi fallback backend
- `src/python_refactor_mcp/backends/rope_backend.py` — rope refactoring backend
- `src/python_refactor_mcp/tools/` — tool orchestration modules
- `src/python_refactor_mcp/util/` — LSP client, diff helpers, shared utilities

## Tool Catalog (109 tools)

The server advertises one bounded profile at startup. Set
`PYTHON_REFACTOR_MCP_TOOL_PROFILE` before launch; unknown values fail closed.

| Profile | Advertised count | Purpose |
|---|---:|---|
| `refactoring` (default) | 76 | Every mutating tool plus the inspection, preview, diagnostics, history, and recovery tools needed for safe changes |
| `analysis` | 57 | Every read-only tool for navigation, diagnostics, search, metrics, security inspection, and status |

Each profile must remain below the reliability budget of 80. Their union is
contract-tested against the complete catalog, so profile partitioning cannot
make an existing tool unreachable.

The canonical catalog is the single `tool_registry.py::TOOL_RECORDS` table.
Tools are organized into these categories:

### Analysis (19 tools)
`find_references`, `find_type_users`, `get_type_info`, `get_completions`, `get_documentation`, `get_signature_help`, `get_document_highlights`, `get_inlay_hints`, `get_semantic_tokens`, `get_diagnostics`, `get_workspace_diagnostics`, `deep_type_inference`, `get_type_hint_string`, `get_syntax_errors`, `get_context`, `get_all_names`, `create_type_stubs`, `check_type_stub_freshness`, `test_impact_select`

### Navigation (10 tools)
`goto_definition`, `get_declaration`, `get_type_definition`, `find_implementations`, `get_folding_ranges`, `get_symbol_outline`, `call_hierarchy`, `type_hierarchy`, `selection_range`, `get_module_public_api`

### Refactoring (42 tools)
`rename_symbol`, `prepare_rename`, `extract_method`, `extract_class`, `extract_superclass`, `convert_to_dataclass`, `convert_to_pydantic`, `convert_to_typeddict`, `convert_function_to_method`, `convert_method_to_function`, `docstring_sync`, `fix_circular_imports`, `extract_variable`, `inline_variable`, `inline_method`, `inline_parameter`, `move_symbol`, `split_module`, `move_module`, `move_method`, `introduce_parameter`, `encapsulate_field`, `local_to_field`, `method_object`, `introduce_factory`, `module_to_package`, `generate_code`, `change_signature`, `argument_normalizer`, `argument_default_inliner`, `restructure`, `use_function`, `apply_code_action`, `organize_imports`, `format_code`, `apply_lint_fixes`, `apply_type_annotations`, `expand_star_imports`, `relatives_to_absolutes`, `froms_to_imports`, `handle_long_imports`, `fix_module_names`

### Search (11 tools)
`find_constructors`, `search_symbols`, `intent_search`, `structural_search`, `structural_replace`, `dead_code_detection`, `unused_symbol_sweep`, `suggest_imports`, `autoimport_search`, `find_unused_imports`, `project_search`

### Metrics & Architecture (10 tools)
`code_metrics`, `get_type_coverage`, `get_coupling_metrics`, `get_module_dependencies`, `check_layer_violations`, `interface_conformance`, `extract_protocol`, `find_duplicated_code`, `find_errors_static`, `get_test_coverage_map`

### History & Change Management (6 tools)
`undo_refactoring`, `redo_refactoring`, `get_refactoring_history`, `begin_change_stack`, `commit_change_stack`, `rollback_change_stack`

### Composite & Utilities (11 tools)
`diff_preview`, `refactor_transaction`, `get_keyword_help`, `get_sub_definitions`, `simulate_execution`, `list_environments`, `restart_server`, `multi_project_rename`, `security_scan`, `security_autofix`, `server_status`

### Annotation Categories
- `READ_ONLY_ANNOTATIONS` — read-only, idempotent (analysis, navigation, search, metrics)
- `ADDITIVE_ANNOTATIONS` — mutations that only add, never rewrite existing content (`create_type_stubs`, `begin_change_stack`)
- `DESTRUCTIVE_ANNOTATIONS` — tools that rewrite existing content, including whole-file rewriters (`format_code`, `apply_lint_fixes`, `organize_imports`, import rewriters, `apply_code_action`, `apply_type_annotations`); `apply`-bearing tools default to preview mode

## Common Agent Workflow Patterns

### Explore an unfamiliar file
1. `get_symbol_outline(file_path=<file>)` — get the symbol tree.
2. `get_type_info` on interesting symbols — confirm types and docs.
3. `goto_definition` — navigate to source of imported symbols.

### Find and fix a diagnostic error
1. `get_workspace_diagnostics()` — locate files with errors.
2. `get_diagnostics(file_path=<file>)` — inspect specific diagnostics.
3. `apply_code_action(file_path, line, character)` — list `available_actions`.
4. Choose an `action_title`; call with that title and `apply=False` to preview, then the same title with `apply=True` to apply.
5. `get_diagnostics(file_path=<file>)` again to confirm the error is gone.

### Safe rename
1. `prepare_rename` — verify the symbol is renameable.
2. `find_references` — confirm scope and count of usages.
3. `rename_symbol(apply=False, include_diff=True)` — preview all reference updates.
4. `rename_symbol(apply=True)` — apply.
5. `get_diagnostics` — verify.

### Add or clean up imports
1. `suggest_imports(symbol, file_path)` — get import statement options.
2. `organize_imports(file_path, apply=True)` — sort and deduplicate after insertion.

### Preview before applying
1. For a tool that exposes `apply`, generate edits with `apply=False`.
2. Pass the returned `edits` to `diff_preview(edits)` to review the unified diff.
3. Re-call the same tool with `apply=True` when the diff looks correct.

Transactions, history/change-stack operations and `create_type_stubs` act immediately; read their contracts before calling. Post-apply `diagnostics_after=null` means diagnostics were unavailable, not that the file is clean.

## Key Model Fields

- `TypeInfo`: `type_string`, `documentation`, `source` (pyright/jedi).
- `Diagnostic`: `file_path`, `range`, `severity`, `message`, `code`.
- `RefactorResult`: `edits` (list of `TextEdit`), `files_affected`, `applied`, `diagnostics_after`.
- `SymbolOutlineItem`: `name`, `kind`, `file_path`, `range`, `selection_range`, `children`.
- `SymbolOutlineResult` (`get_symbol_outline`): `items`, `total_count`, `offset`, `truncated`, `total_nodes`, `returned_nodes`.

## Default Payload Bounds

Callers pass `null` to opt out; always check `truncated`.

| Tool | Bound | Default |
|---|---|---|
| `get_symbol_outline` (workspace scan only) | `limit` roots / `max_nodes` roots+descendants | 500 / 250 |
| `search_symbols` | `limit` | 200 |
| `dead_code_detection` | `limit` | 200 |
| `code_metrics` | `limit` on `functions` (cyclomatic desc; aggregates uncapped) | 200 |
| `get_module_dependencies` | `limit` on `dependencies` (`modules`/cycles uncapped) | 500 |
- `DiffPreview`: `file_path`, `unified_diff`.

## Deep Historical Material

Historical implementation plans and prompts have been removed (available in git history).
