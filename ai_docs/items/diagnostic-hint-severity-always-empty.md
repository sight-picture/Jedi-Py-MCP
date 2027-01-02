# diagnostic-hint-severity-always-empty — Settle the advertised hint severity

**row:** `diagnostic-hint-severity-always-empty` · **pri:** `Low` · **size:** `M`

## Anchors

- `src/python_refactor_mcp/backends/pyright_lsp.py`
- `src/python_refactor_mcp/tool_params.py`

## Acceptance

- [ ] Either hint severity returns Pyright hints (a public output change) or the documentation stops promising them.

## Evidence

- Pre-existing · L1 · P2 · I5. Public pulls drop hints (PR #267 kept that behaviour deliberately).

## Notes

2027-01-02, f7df0b1. Source trace shows pyright_lsp.py:723,763 removes hints before tools/analysis/diagnostics.py:130–134 filters every scope. Gated pytest tests/unit -k diagnostics passed 75 existing cases. Reviewed option returns hints on explicit filter only and preserves default ordering, limits and summary counts. D8 pending for new public results. Documentation alone leaves the accepted filter empty.
