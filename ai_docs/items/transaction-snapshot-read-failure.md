# transaction-snapshot-read-failure — Reject failed transaction snapshots

**row:** `transaction-snapshot-read-failure` · **pri:** `Low` · **size:** `S` · **verified:** `e0583131e221efcf50d8f61923e373673dd3e6b2`

## Anchors

- `src/python_refactor_mcp/tools/composite.py:131`
- `tests/unit/test_refactor_transaction.py`

## Acceptance

- [ ] A transient OSError while snapshotting an existing transaction target refuses before backend edits, rather than returning a successful transaction with a fabricated added-file diff; observe the regression red before the fix.

## Evidence

- doc-audit bad-code-surfacing 2026-12-26: L2 / pre-existing / P2 / I5. Snapshot OSError is replaced with an empty string at composite.py:134; apply_transaction then succeeds and diff construction treats the existing file as newly added.
- Gated repro: existing `value = 1` becomes `value = 2` after one injected PermissionError; result `applied=true` contains `@@ -0,0 +1 @@` and only `+value = 2`, omitting the old line. Repro script/result: C:/Users/daryl/.codex/scratchpads/jedi-doc-audit-20261226/bad_code/.

## Context

- Refuse the failed original-source read before applying; do not fabricate source content.
- Operator approved filing on 2026-12-26; product implementation was not authorized by this documentation pass.
