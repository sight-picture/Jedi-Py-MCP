# apply-edits-not-undoable — Make ordinary applies undoable

**row:** `apply-edits-not-undoable` · **pri:** `Medium` · **size:** `M` · **verified:** `258c8c9b34025a452db06285f2a0a71f23b970c9`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`
- `src/python_refactor_mcp/util/diff.py`

## Acceptance

- [ ] An apply=True edit made outside a stack is undone by undo_refactoring, or the tool text states that it is not.

## Evidence

- Pre-existing · L1 · P2 · I5. Probed by the first change-stack planner (2026-12-25); a plain text-only rename leaves get_refactoring_history empty (rope-moves implementer, 2026-12-26).
