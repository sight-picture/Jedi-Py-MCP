# inline-argument-precedence — Preserve argument precedence during method inlining

**row:** `inline-argument-precedence` · **pri:** `Medium` · **size:** `S` · **verified:** `bacbb04f12406c98713e2bc389192bbedfc0755b`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py:702`
- `tests/unit/test_rope_backend.py:1915`

## Acceptance

- [ ] Preserve the original result in the case below across inline entry points, or refuse the unsafe rewrite before editing. Check preview and apply agree.

## Evidence

- L1 · pre-existing · P1 · I5. Backend inline_method apply through _run_at on 7cb20be, executed its output in a scratch fixture. A function assigning b = a * 10 and returning b, called as f(10+10), becomes b = 10+10 * 10 followed by x = b. The result is 110 instead of 200. Compilation alone accepts the rewrite.
