# transaction-abort-keeps-ignored-file-edits — Revert ignored-file edits on transaction abort

**row:** `transaction-abort-keeps-ignored-file-edits` · **pri:** `Low` · **size:** `S` · **verified:** `d0c3fb57e4c60444b2fe47ae667e93894d5e7e2e`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] An aborted refactor_transaction leaves every file byte-identical.

## Evidence

- Pre-existing · L2 · P2 · I5. rope-moves planner (2026-12-26).
