# inline-async-writes-wrong-await — Refuse or fix inlining async functions

**row:** `inline-async-writes-wrong-await` · **pri:** `Medium` · **size:** `S`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] Inlining an async function produces code that runs, or refuses before writing.

## Evidence

- Pre-existing · L2 · P1 · I5. Planner probe writes "await 1" (compiles, TypeError at run time). Not re-run by the orchestrator.

## Notes

2027-01-02. Gated tests/unit/test_rope_backend.py -k inline passed 36 tests on 7cb20be. Actual _run_at apply to async def f returning 1 and async g awaiting f() through inline_method, inline and inline_parameter wrote return await 1, causing TypeError. All dispatch through rope_backend.py:673–708 including transactions. Cold review agreed refusing resolved async function bodies would cover all routes. D8 approval pending because this would newly refuse some valid calls. Preserve parameter and variable edits inside async functions.

2027-01-02 operator decision supersedes the pending question above. Narrow typed refusals are approved where necessary to prevent unsafe rewrites. Preserve unrelated edits inside async functions. Record the migration under ADR 0001 and hold the breaking PR for review.
