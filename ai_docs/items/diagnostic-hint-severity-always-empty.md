# diagnostic-hint-severity-always-empty — Settle the advertised hint severity

**row:** `diagnostic-hint-severity-always-empty` · **pri:** `Low` · **size:** `M` · **verified:** `0415ac86c2a2ed5d8de8407d68b958866f77db1f`

## Anchors

- `src/python_refactor_mcp/backends/pyright_lsp.py`
- `src/python_refactor_mcp/tool_params.py`

## Acceptance

- [ ] Either hint severity returns Pyright hints (a public output change) or the documentation stops promising them.

## Evidence

- Pre-existing · L1 · P2 · I5. Public pulls drop hints (PR #267 kept that behaviour deliberately).
