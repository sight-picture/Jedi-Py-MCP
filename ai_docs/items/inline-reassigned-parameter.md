# inline-reassigned-parameter — Preserve reassigned parameter reads during method inlining

**row:** `inline-reassigned-parameter` · **pri:** `Medium` · **size:** `S` · **verified:** `bacbb04f12406c98713e2bc389192bbedfc0755b`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py:702`
- `tests/unit/test_rope_backend.py:1915`

## Acceptance

- [ ] Preserve the original result in the case below across inline entry points, or refuse the unsafe rewrite before editing. Check preview and apply agree.

## Evidence

- L1 · pre-existing · P1 · I5. Backend inline_method apply through _run_at on 7cb20be, executed its output in a scratch fixture. A function assigning a = a * 10 and returning a, called as f(20), becomes a = 20 * 10 followed by x = 20. The result is 20 instead of 200. Compilation alone accepts the rewrite.
