# redo-overwrites-outside-edits — Refuse redo over outside edits

**row:** `redo-overwrites-outside-edits` · **pri:** `Critical` · **size:** `S` · **verified:** `05bdfc450c39acdf5e585ef6bd247ffc22cbd782`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] redo_refactoring refuses, writing nothing, when a target file differs from the content the undo left.

## Evidence

- Pre-existing · L1 · P0 · I3. Reproduced 2026-12-25: undo, edit by hand, redo replaces the hand edit. Needs the inverse of the comparison added for change-stack-commit-rollback-data-loss.
