# history-files-affected-empty — Report affected files in history

**row:** `history-files-affected-empty` · **pri:** `Low` · **size:** `S` · **verified:** `258c8c9b34025a452db06285f2a0a71f23b970c9`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] Each history entry lists the files it changed.

## Evidence

- Pre-existing · L1 · P2 · I5. Source reading: it reads a resources attribute that ChangeSet does not have.
