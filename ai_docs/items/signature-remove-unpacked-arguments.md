# signature-remove-unpacked-arguments — Handle unpacked calls when changing signatures

**row:** `signature-remove-unpacked-arguments` · **pri:** `Medium` · **size:** `S` · **verified:** `bacbb04f12406c98713e2bc389192bbedfc0755b` · **deps:** `inline-default-breaks-call-sites`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py:1619`
- `tests/unit/test_rope_backend.py:435`

## Acceptance

- [ ] Preserve surviving argument bindings when removing a parameter at calls with positional unpacking. Check other non-inline operations using the same argument reconstruction. Reuse the inline-default preflight where applicable.
- [ ] Keep the existing successful starred-call contract. New refusals require an operator decision, ADR and migration notes.

## Evidence

- L2 · pre-existing · P1 · I5. Machine-gated apply on bacbb04 for def f(a=7,b=4) returning b, x=(1,2), y=(). Removing index 0 leaves f(*x) unchanged and raises TypeError. It changes f(*x,*y) to f(*y), returning 4 instead of 2. The existing acceptance test only checks the rewritten header.
