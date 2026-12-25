# introduce-parameter-body-match-unchecked — Check introduce_parameter body matches

**row:** `introduce-parameter-body-match-unchecked` · **pri:** `Medium` · **size:** `M` · **verified:** `1f797d88bc3c0a95da9dc8426d3532bc1c4d1946`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] A match that is not the named expression, or a default unresolvable at the definition, is refused before writing.

## Evidence

- Pre-existing · L2 · P1 · I5. Planner probe: x.name vs y.name, class scope, locals, match patterns. Not re-run by the orchestrator.
