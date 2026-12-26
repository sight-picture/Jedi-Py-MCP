# stack-rollback-transaction-newlines — Restore line endings on stack rollback

**row:** `stack-rollback-transaction-newlines` · **pri:** `Low` · **size:** `S` · **verified:** `d0c3fb57e4c60444b2fe47ae667e93894d5e7e2e`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] rollback_change_stack restores bytes for files changed by a refactor_transaction inside the stack.

## Evidence

- Pre-existing · L2 · P2 · I5. rope-moves implementer (2026-12-26).
