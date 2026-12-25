# dead-code-omits-unused-bindings — Report the other unused binding kinds

**row:** `dead-code-omits-unused-bindings` · **pri:** `Low` · **size:** `M` · **verified:** `0415ac86c2a2ed5d8de8407d68b958866f77db1f`

## Anchors

- `src/python_refactor_mcp/tools/search/dead_code.py`

## Acceptance

- [ ] Each further binding kind added has a false-positive test; imports need a cross-file consumer check.

## Evidence

- Pre-existing · L1 · P2 · I5. Unused imports, parameters, nested defs and classes, loop and unpacking targets and unreachable blocks were excluded from PR #267 as false-positive risks.
