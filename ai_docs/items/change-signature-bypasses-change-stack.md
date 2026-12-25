# change-signature-bypasses-change-stack — change_signature apply is not recorded for rollback

**row:** `change-signature-bypasses-change-stack` · **pri:** `Medium` · **size:** `S` · **verified:** `a9f1e6696cf35d805a32ad88ebe78ce671791f6c`

## Anchors

- `src/python_refactor_mcp/tools/refactoring/signature.py:51`
- `tests/unit/test_refactoring_tools.py`

## Acceptance

- [ ] An applied `change_signature` inside a change stack is undone by rolling the stack back.
- [ ] A test fails on the current apply path.

## Evidence

- Pre-existing · L1 · P1 · I5. `change_signature` applies with `rope.apply_edits(corrected)` directly, while other applying tools record through the change stack, so rollback probably misses it. Source reading only; not reproduced.

## Notes

2026-12-25: after #261 the write is RopeBackend._apply_edits inside change_signature; split_module apply=True also writes directly (apply_text_edits_atomically), same bypass.
