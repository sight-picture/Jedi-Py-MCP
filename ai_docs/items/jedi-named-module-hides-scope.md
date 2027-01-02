# jedi-named-module-hides-scope — Keep the enclosing scope on statement keywords

**row:** `jedi-named-module-hides-scope` · **pri:** `Low` · **size:** `S` · **verified:** `723143eaea9a993833b1234d69e5e76c42208007`

## Anchors

- `src/python_refactor_mcp/backends/jedi_backend.py:584`
- `tests/unit/test_jedi_backend.py:129`

## Acceptance

- [ ] A cursor on an assert keyword inside a function and a cursor on its expression report the same enclosing function even if Jedi returns a named module. Preserve real module scope.

## Evidence

- L2 · pre-existing · P2 · I5. On 5927912 get_context at zero-based (128,6) in tests/unit/test_jedi_backend.py twice returned the module, while (128,13) returned the function. The empty-name guard also present on ab28774 skips AST scope selection for named modules, losing navigation context.
