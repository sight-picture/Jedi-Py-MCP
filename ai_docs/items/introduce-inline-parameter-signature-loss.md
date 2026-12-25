# introduce-inline-parameter-signature-loss — introduce and inline parameter change signatures beyond the request

**row:** `introduce-inline-parameter-signature-loss` · **pri:** `Medium` · **size:** `M` · **verified:** `0176ecf8181a60c4d3e592a70dde9964890c8d5d`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py:1225`
- `src/python_refactor_mcp/backends/rope_backend.py:1486`
- `tests/unit/test_rope_backend.py`

## Acceptance

- [ ] `introduce_parameter` and `inline_parameter` keep existing parameter annotations, or refuse before writing.
- [ ] `introduce_parameter` on a `*args` function does not change which parameter existing positional arguments bind to, or refuses.
- [ ] Tests fail on the current behavior.

## Evidence

- Pre-existing · L1 · P1 · I5. Probed by the planner of the small Rope rows (2026-12-25): annotations are dropped silently; on `*args` functions the new parameter takes over extra positional arguments. Not re-probed by the implementer.
