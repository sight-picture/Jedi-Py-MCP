# rope-skips-unlistable-folders — Fail when rope cannot list a folder

**row:** `rope-skips-unlistable-folders` · **pri:** `Low` · **size:** `S` · **verified:** `258c8c9b34025a452db06285f2a0a71f23b970c9`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] A rope refactoring over a tree with an unlistable folder fails with a typed error before writing.

## Evidence

- Pre-existing · L2 · P2 · I5. rope Folder.get_children returns [] on OSError (third-party source, rope-outputs planner).
