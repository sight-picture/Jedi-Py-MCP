# change-stack-commit-rollback-data-loss — Stop the change stack destroying edits

**row:** `change-stack-commit-rollback-data-loss` · **pri:** `Critical` · **size:** `M` · **verified:** `05bdfc450c39acdf5e585ef6bd247ffc22cbd782`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] commit_change_stack writes nothing; rollback and undo_refactoring restore only the stack own changes and refuse, writing nothing, when a file changed outside them.

## Evidence

- Pre-existing · L1 · P0 · I3. Reproduced 2026-12-25: rename, later write, commit silently reverted the write; undo then rollback reverted an earlier committed stack.
