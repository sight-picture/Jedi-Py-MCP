# generated-output-inventory-errors — Detect incomplete generated-output inventories

**row:** `generated-output-inventory-errors` · **pri:** `Medium` · **size:** `M`

## Anchors

- `src/python_refactor_mcp/tools/analysis/type_stubs.py`
- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] Stub creation reports an inaccessible generated subtree through its typed error channel before publication.
- [ ] Rope split rejects an inaccessible generated subtree before trusting its generated file inventory.
- [ ] Both callers continue to inventory readable generated output.

## Evidence

- Pre-existing, L2, P2, I5. `Path.rglob` suppresses traversal errors. Stub creation can report no output or publish an incomplete inventory, and the Rope split check can miss an unexpected generated Python file in a denied directory.
