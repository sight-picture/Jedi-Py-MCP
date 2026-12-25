# inline-async-writes-wrong-await — Refuse or fix inlining async functions

**row:** `inline-async-writes-wrong-await` · **pri:** `Medium` · **size:** `S` · **verified:** `1f797d88bc3c0a95da9dc8426d3532bc1c4d1946`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] Inlining an async function produces code that runs, or refuses before writing.

## Evidence

- Pre-existing · L2 · P1 · I5. Planner probe writes "await 1" (compiles, TypeError at run time). Not re-run by the orchestrator.
