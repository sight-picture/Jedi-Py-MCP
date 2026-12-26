# rename-fails-on-latin1-importer — Rename through a latin-1 importer

**row:** `rename-fails-on-latin1-importer` · **pri:** `Low` · **size:** `S` · **verified:** `a3babf7ff35ea84f72fe6cbabb7e045eebeae814`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] rename_symbol succeeds when an affected importer is latin-1 with a coding cookie, and keeps its encoding.

## Evidence

- Pre-existing · L2 · P2 · I5. Seen by the redo planner and code reviewer (2026-12-26); failing line not pinned. Check bom-mishandled-edit-paths first: the mechanism may be shared.
