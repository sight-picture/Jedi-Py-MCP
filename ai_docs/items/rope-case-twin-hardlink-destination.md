# rope-case-twin-hardlink-destination — Refuse occupied case-only rename targets

**row:** `rope-case-twin-hardlink-destination` · **pri:** `Low` · **size:** `S` · **verified:** `1c164951123316e1d1f588d5c9ff31cac7532bff`

## Anchors

- `src/python_refactor_mcp/backends/rope_project.py:82`
- `src/python_refactor_mcp/backends/rope_project.py:127`
- `tests/unit/test_rope_move_safety.py`

## Acceptance

- [ ] Distinguish a genuine case-only spelling change of one directory entry from two entries pointing to the same file. Refuse the occupied destination before a move per ADR 0023.
- [ ] Preserve valid case-only renames on case-insensitive filesystems and check the ordered move sequence.

## Evidence

- L2 · pre-existing · P2 · I5. On a case-sensitive Windows directory create Mod.py, then hard link mod.py to it. Directory listing shows two entries. Both names fold alike and samefile returns true. On d2402ba the unchanged guard from 1b369fb let require_free_destinations accept an exact MoveResource from Mod.py to mod.py. Preflight only. No overwrite demonstrated.
