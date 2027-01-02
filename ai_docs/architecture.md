# Architecture
<!-- purpose: Compact system architecture reference — backends, tool surface, runtime flow. -->

Purpose: compact architecture reference for AI contributors.

## Code Map

| Domain / Feature | Source path(s) | Key types | Tests |
|---|---|---|---|
| Server lifecycle & tool registration | `src/python_refactor_mcp/server.py`, `src/python_refactor_mcp/tool_registry.py`, `src/python_refactor_mcp/tool_runtime.py` | `TOOL_RECORDS`, `tool_error_boundary` | `tests/unit/test_server.py`, `tests/unit/test_error_boundary.py`, `tests/contract/` |
| Config & workspace discovery | `src/python_refactor_mcp/config.py`, `src/python_refactor_mcp/workspace_registry.py`, `src/python_refactor_mcp/tool_runtime.py` | `ServerConfig`, `ToolProfile`, `WorkspaceRegistry`, `MultiWorkspaceContext` | `tests/unit/` |
| Shared response models | `src/python_refactor_mcp/models.py` | `TypeInfo`, `Diagnostic`, `RefactorResult`, `SymbolOutlineItem`, `DiffPreview` | `tests/unit/` |
| Error types | `src/python_refactor_mcp/errors.py` | `BackendError` subclasses | `tests/unit/` |
| Pyright LSP backend | `src/python_refactor_mcp/backends/pyright_lsp.py` | `PyrightLSPClient` | `tests/unit/`, `tests/integration/` |
| Jedi backend | `src/python_refactor_mcp/backends/jedi_backend.py` | `JediBackend` | `tests/unit/` |
| rope backend | `src/python_refactor_mcp/backends/rope_backend.py` | `RopeBackend` | `tests/unit/` |
| rope project and tree rules (no workspace settings or saved data, no version control, no overwrite) | `src/python_refactor_mcp/backends/rope_project.py` | `WorkspaceProject`, `require_free_destinations` | `tests/unit/test_rope_workspace_trust.py`, `tests/unit/test_rope_move_safety.py` |
| Shared backend threading helper | `src/python_refactor_mcp/backends/_threading.py` | `run_in_thread` | `tests/unit/` |
| LibCST apply foundation | `src/python_refactor_mcp/util/cst_apply.py` | CST apply/codemod helpers | `tests/unit/` |
| Tool orchestration | `src/python_refactor_mcp/tools/analysis/`, `src/python_refactor_mcp/tools/navigation/`, `src/python_refactor_mcp/tools/refactoring/`, `src/python_refactor_mcp/tools/search/`, `src/python_refactor_mcp/tools/metrics/`, `src/python_refactor_mcp/tools/composite.py` | per-category tool implementations | `tests/unit/`, `tests/contract/` |
| Shared LSP/diff/path utilities | `src/python_refactor_mcp/util/` | LSP client, diff, path helpers | `tests/unit/` |
| Developer tooling | `scripts/` | Changelog validation, release/reinstall, builds, integration launcher, intent benchmark | `tests/unit/test_bump_reinstall.py`, `tests/unit/test_intent_benchmark_metrics.py`, `benchmarks/intent-search-queries.json` |

## Entry points

| Entry point | Starts |
|---|---|
| `src/python_refactor_mcp/__main__.py` | CLI entry — parses the optional `workspace_root` argument, calls `server.run_server()` |
| `python-refactor-mcp` console script (`pyproject.toml`) | Installed-package equivalent of `__main__.py` |

## Backend Roles

| Backend | Role | Fallback |
|---------|------|---------|
| Pyright (`pyright-langserver`) | Type-aware semantic analysis, diagnostics, navigation, code actions | None — primary for typed analysis |
| Jedi | Dynamic fallback analysis, completions, environment discovery | Used when Pyright unavailable or for dynamic code |
| rope | Mutation-safe refactoring edits, rename, extract, move | None — primary for AST-level mutations |

## Tool Surface

See `domains/python-refactor/reference.md` for the categorized tool surface and the authoritative tool count. Do not duplicate the count here — it drifts.

## Runtime Flow

1. `config.py` selects and validates the bounded tool profile before registration.
2. Optional CLI `workspace_root` pre-warms one workspace WITHOUT selecting it (single-project registrations only); path-bearing tool calls (including `root_path`, and `directory` on the four scan tools) discover and select project roots. A path-less call resolves only to a sole selected workspace, else `[AMBIGUOUS_WORKSPACE]` (ADR 0007, ADR 0012).
3. `config.py` resolves the interpreter and `pyrightconfig.json` for each discovered workspace.
4. `build_server(root)` wires `workspace_lifespan(root)` (one `WorkspaceRegistry` per server, teardown guaranteed) and the tools of `tool_registry.TOOL_RECORDS`; the lifespan yields a `MultiWorkspaceContext`; backends initialize per workspace.
5. Incoming tool calls are routed through `src/python_refactor_mcp/tools/` orchestration modules.
6. Tools with an `apply` parameter default to preview (`apply=False`); transaction, change-stack/history and stub-generation operations act immediately under their individual contracts.
7. Applying a preview-capable tool writes changes and may return post-change diagnostics; `diagnostics_after=null` means unavailable, while an empty list means no diagnostics were reported.

## Key Model Types

| Model | Fields |
|-------|--------|
| `TypeInfo` | `type_string`, `documentation`, `source` (pyright/jedi) |
| `Diagnostic` | `file_path`, `range`, `severity`, `message`, `code` |
| `RefactorResult` | `edits`, `files_affected`, `applied`, `diagnostics_after` |
| `SymbolOutlineItem` | `name`, `kind`, `file_path`, `range`, `selection_range`, `children` |
| `DiffPreview` | `file_path`, `unified_diff` |

## Known Gaps

- `list_environments` may return empty results depending on virtualenv layout (known Jedi discovery limitation).
- Ignore-comment suppression (`# type: ignore`, `# pyright: ignore[...]`) is Pyright's, honoring `enableTypeIgnoreComments`; the client does not filter diagnostics itself.
