# hierarchy-followup-stale-positions — A concurrent resync can stale hierarchy item positions

**row:** `hierarchy-followup-stale-positions` · **pri:** `Low` · **size:** `S` · **verified:** `810b0dce4abdcfb60b1a036f7742ffb31ab4dd5e`

## Anchors

- `src/python_refactor_mcp/backends/pyright_lsp.py:1316`

## Acceptance

- [ ] A call or type hierarchy follow-up does not use positions from a document that was resynced after its prepare request.

## Evidence

- Introduced by #260 · L2-L3 · P2 · I5 (narrow window between two requests of one traversal; needs a concurrent request and an on-disk edit). Source reading only.
