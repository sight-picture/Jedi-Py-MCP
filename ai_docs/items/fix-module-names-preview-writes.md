# fix-module-names-preview-writes — Keep the fix_module_names preview off disk

**row:** `fix-module-names-preview-writes` · **pri:** `Medium` · **size:** `M` · **verified:** `d0c3fb57e4c60444b2fe47ae667e93894d5e7e2e`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] A preview leaves the tree and the undo and redo history unchanged.

## Evidence

- Pre-existing · L1 · P2 · I5. rope-moves planner (2026-12-26); an interrupted preview leaves renames applied.
