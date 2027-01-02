# introduce-parameter-body-match-unchecked — Check introduce_parameter body matches

**row:** `introduce-parameter-body-match-unchecked` · **pri:** `Medium` · **size:** `M`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] A match that is not the named expression, or a default unresolvable at the definition, is refused before writing.

## Evidence

- Pre-existing · L2 · P1 · I5. Planner probe: x.name vs y.name, class scope, locals, match patterns. Not re-run by the orchestrator.

## Notes

2027-01-02. Gated _run_at probe on 723143e reproduced x.name and y.name both becoming p, case C.name turning into capture, a nested binding collision and def f(p=MISSING). Existing introduce_parameter selection passed 20 tests. Cold review agreed static validation is needed at rope_backend.py:720–743. Awaiting D8 approval for literal or provably bound defaults and refusing uncertain matches. Preserve numeric selections including decimal spans, correct the body substitution and cover preview and apply.

2027-01-02 operator approved narrow typed refusals where necessary to prevent unsafe refactorings, with ADR and migration notes and review before merge. Approval does not cover blanket restrictions on otherwise safe inputs. The broader proposal above remains undecided.
