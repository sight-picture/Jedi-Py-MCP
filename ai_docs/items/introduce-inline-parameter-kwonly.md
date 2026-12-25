# introduce-inline-parameter-kwonly — introduce_parameter/inline_parameter break keyword-only targets

**row:** `introduce-inline-parameter-kwonly` · **pri:** `Low` · **size:** `S` · **verified:** `56acf734d43c24c331918b47ac75a7fbe6956ad4`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py:1200`
- `src/python_refactor_mcp/backends/rope_backend.py:1219`
- `src/python_refactor_mcp/backends/rope_backend.py:1487`
- `src/python_refactor_mcp/backends/rope_backend.py:1501`

## Acceptance

- [ ] introduce_parameter and inline_parameter on a function with a bare star either raise a typed ToolInputError leaving the file untouched, or produce output that ast.parse accepts.
- [ ] A red-first unit test per tool covers a keyword-only target and asserts the applied bytes or the typed error.

## Evidence

- Found by the rope-signature-gaps cold review (PR #220); sibling of rope-signature-override-and-kwonly-gaps, which covers change_signature only. Re-derived on 56acf73: introduce_parameter on def g(a, *, b=1) still yields the unparseable 'def g(a, x=5=5, *):'; neither tool has a keyword-only guard.

## Notes

Parked 2026-12-25 after two amended plans each drew a new finding; re-plan from the row. Known: inline, inline_method and refactor_transaction also write unparseable code (kwonly, *args, async); inlining beside a duplicate def rewrites the other header; refusals must name the calling tool; strip a BOM before parsing instead of refusing BOM files (inline_parameter on a BOM file works when the def is not on line 1); breaking notes must list *args, async and same-name refusals.
