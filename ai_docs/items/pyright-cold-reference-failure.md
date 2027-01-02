# pyright-cold-reference-failure — Diagnose failed reference queries during workspace setup

**row:** `pyright-cold-reference-failure` · **pri:** `Low` · **size:** `M`

## Anchors

- `src/python_refactor_mcp/tools/analysis/references.py:88`
- `src/python_refactor_mcp/backends/pyright_lsp.py:1138`
- `tests/unit/test_pyright_lsp.py`

## Acceptance

- [ ] Isolate the failing stage of a cold reference lookup during environment setup. Distinguish an unavailable environment from a lost request using backend diagnostics.
- [ ] Ensure a valid reference query on a ready workspace returns the resolved locations. Preserve explicit failures for genuinely unavailable backends.

## Evidence

- L1 · unknown origin · P2 · I5. During locked environment setup on ab28774, python_analysis.find_references at pyright_lsp.py (1353,18 zero-based) returned "[PYRIGHT_BACKEND] Type-analysis backend failed; check server_status and retry. Failure ID: e3e6fd064171." The caller received no references. Server 0.5.0 reported running and not degraded. After sync the same query returned one Pyright location without backend failures. Cause unverified.
