# rope-moved-configured-root-reopen — Handle a moved source folder when reopening a workspace

**row:** `rope-moved-configured-root-reopen` · **pri:** `Low` · **size:** `M` · **verified:** `65e36ae05496d6932bba504d3e3065ce307209c7`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py:889`
- `src/python_refactor_mcp/backends/rope_project.py:249`
- `tests/unit/test_rope_move_safety.py`

## Acceptance

- [ ] Reopen a workspace after a package move invalidates a configured source folder. Handle the missing folder explicitly without modifying user settings or silently choosing a replacement.
- [ ] Verify recovery with corrected settings and preserve valid configured roots.

## Evidence

- L2 · pre-existing · P2 · I5. On 4c42c22 with Rope 1.16.0, create Pkg/__init__.py and Pkg/src/a.py on a case-sensitive volume. Set source_folders = ["Pkg/src"] in the user pytool.toml [tool.rope] section. Apply fix_module_names. The package becomes pkg. Reconstructing WorkspaceProject raises "ResourceNotFoundError Resource <Pkg/src> does not exist" in rope/base/project.py:234–237. A constructor given pkg/src succeeds.
