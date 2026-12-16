# rope-multi-project-history-loses-root — Preserve project identity in Rope undo

**row:** `rope-multi-project-history-loses-root` · **pri:** `Critical` · **size:** `S`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py:1730`
- `src/python_refactor_mcp/backends/rope_backend.py:2083`
- `tests/unit/test_rope_backend.py:736`

## Acceptance

- [ ] After a multi-project rename, restart the primary backend and undo and redo. Each affected file is restored or reapplied in its original project, and a same-named primary-project file is unchanged.
- [ ] Unresolvable project identity in old history never causes writes. Verify behavior for existing single-project history and current multi-project transactional rollback.
- [ ] Obtain operator approval under D8 before changing the persisted-history format or making another one-way design decision. Apply ADR 0001 and provide a migration note if public behavior breaks.

## Evidence

- Pre-existing · L0 · P0 · I3. On unchanged base `b92911ce47b3dc0c3f9d62be98cba65125cc51c2`, the ordinary multi-project rename of plain UTF-8 updated the consumer. After closing and reopening the primary backend, undo overwrote a same-named primary-project file with the consumer's prior contents and left the consumer renamed.
- The app registers the combined change on the primary project. Locked Rope 1.16 serializes each resource's relative path without its originating project, then resolves it against the primary project on deserialization.
- The gated scratch witness `test_rope_bom_persisted_edge.py` reproduced the unchanged-base failure. The existing undo test exercises the original backend instance only. The BOM planner and sanctioned-root path admission rows concern separate mechanisms.

## Context

- Re-derive the complete native history path and legacy behavior before choosing a design. Preserve transactional guarantees while avoiding writes through ambiguous old records.
