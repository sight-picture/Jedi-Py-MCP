# close-serialization-test-leaks-close — Isolate the rope close serialization test

**row:** `close-serialization-test-leaks-close` · **pri:** `Low` · **size:** `S` · **verified:** `258c8c9b34025a452db06285f2a0a71f23b970c9`

## Anchors

- `tests/unit/test_rope_serialization.py`

## Acceptance

- [ ] The test passes with every thread job delayed, without widening a timeout.

## Evidence

- Pre-existing · L2 · P2 · I5. Reproduced on base by the worktree-tests planner under delayed thread starts.
