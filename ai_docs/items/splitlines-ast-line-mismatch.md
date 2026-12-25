# splitlines-ast-line-mismatch — Split lines the way ast counts them

**row:** `splitlines-ast-line-mismatch` · **pri:** `Low` · **size:** `M` · **verified:** `1f797d88bc3c0a95da9dc8426d3532bc1c4d1946`

## Anchors

- `src/python_refactor_mcp/tools/search/_helpers.py`
- `src/python_refactor_mcp/tools/search/constructors.py`
- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] A file containing a form feed reports the same positions as ast for every definition.

## Evidence

- Pre-existing · L2 · P2 · I5. Source reading; also in hierarchy.py, references.py and pyright_lsp.py.
