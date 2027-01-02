# diagnostic-hint-severity-always-empty — Settle the advertised hint severity

**row:** `diagnostic-hint-severity-always-empty` · **pri:** `Low` · **size:** `M`

## Anchors

- `src/python_refactor_mcp/backends/pyright_lsp.py`
- `src/python_refactor_mcp/tool_params.py`

## Acceptance

- [ ] Include Pyright hints by default in public diagnostics for one file, file lists and workspace scans. An explicit hint filter returns only hints.
- [ ] Count hints in workspace summaries, including files containing only hints. Preserve other severity filters, suppression, pagination and scan failure handling.
- [ ] Document the public output change in an ADR and migration fragment.

## Evidence

- Pre-existing · L1 · P2 · I5. Public pulls drop hints (PR #267 kept that behaviour deliberately).

## Notes

2027-01-02, f7df0b1. Source trace shows pyright_lsp.py:723,763 removes hints before tools/analysis/diagnostics.py:130–134 filters every scope. Gated pytest tests/unit -k diagnostics passed 75 existing cases. Reviewed option returns hints on explicit filter only and preserves default ordering, limits and summary counts. D8 pending for new public results. Documentation alone leaves the accepted filter empty.

2027-01-02 operator decision supersedes the explicit-only proposal. Include Pyright hints in default public results too. Verify severity filtering, limits and per-file workspace summaries, including files with hints alone. Record the output change and migration under ADR 0001. Hold the breaking PR for review.
