# jedi-fallback-swallows-errors — Report Jedi fallback failures

**row:** `jedi-fallback-swallows-errors` · **pri:** `Low` · **size:** `M` · **verified:** `0415ac86c2a2ed5d8de8407d68b958866f77db1f`

## Anchors

- `src/python_refactor_mcp/tools/navigation/definitions.py`
- `src/python_refactor_mcp/tools/analysis/type_info.py`
- `src/python_refactor_mcp/tools/analysis/completions.py`

## Acceptance

- [ ] A Jedi timeout or error during a fallback reaches the caller as a failure, not as an empty, unknown or null result.

## Evidence

- Pre-existing · L2 · P2 · I5. Wider reach since PR #265: a queued Jedi call can now time out. Found by its plan review and implementer; source reading only.
