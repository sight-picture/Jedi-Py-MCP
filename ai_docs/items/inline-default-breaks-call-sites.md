# inline-default-breaks-call-sites — Keep inline_parameter call sites valid

**row:** `inline-default-breaks-call-sites` · **pri:** `Medium` · **size:** `M` · **verified:** `1f797d88bc3c0a95da9dc8426d3532bc1c4d1946`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] Other-module call sites import the inlined default, and a `f(*x)` call is not rewritten to change meaning; otherwise refuse.

## Evidence

- Pre-existing · L2 · P1 · I5. From the first rope-param planner; not re-run.
