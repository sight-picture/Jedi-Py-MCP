# ast-byte-offsets-used-as-columns — Convert AST byte offsets to columns

**row:** `ast-byte-offsets-used-as-columns` · **pri:** `Low` · **size:** `M` · **verified:** `1f797d88bc3c0a95da9dc8426d3532bc1c4d1946`

## Anchors

- `src/python_refactor_mcp/tools/search/constructors.py`
- `src/python_refactor_mcp/tools/search/_helpers.py`
- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] Ranges on lines with non-ASCII text before the symbol are character columns, with a test.

## Evidence

- Pre-existing · L2 · P2 · I5. Source reading by the bulk-graph planner.
