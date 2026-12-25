# inline-parameter-keeps-parameter — Make inline_parameter match its contract

**row:** `inline-parameter-keeps-parameter` · **pri:** `High` · **size:** `M` · **verified:** `1f797d88bc3c0a95da9dc8426d3532bc1c4d1946`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`
- `docs/tool-reference.md`

## Acceptance

- [ ] inline_parameter removes the parameter, or the docstring and docs state that it keeps it.

## Evidence

- Pre-existing · L0 · P1 · I5. rope is called with remove=False; header tests in PR #270 show the parameter kept.
