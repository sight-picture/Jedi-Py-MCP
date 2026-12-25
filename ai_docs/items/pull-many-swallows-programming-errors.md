# pull-many-swallows-programming-errors — _pull_many records programming errors as scan failures

**row:** `pull-many-swallows-programming-errors` · **pri:** `Low` · **size:** `S`

## Anchors

- `src/python_refactor_mcp/backends/pyright_lsp.py:806`

## Acceptance

- [ ] A stand-in raising TypeError in one slot propagates out of get_diagnostics_many (test), while PyrightError stays a per-file result.

## Evidence

- Remaining half of bl-0052's second box after PR #226 and #228 (CancelledError propagation is done).

## Notes

Plan 2026-12-24: wrap raw BrokenPipeError/ConnectionResetError from ensure_file_open (pyright_lsp.py didOpen) as PyrightError, then narrow. Sites: tools/search/_helpers.py, dead_code.py, unused_symbols.py, structural.py, tools/metrics/test_map.py, constructors.py, tools/navigation/outline.py (also closes outline-dropped-document-errors; raising there is breaking: ADR + changed-breaking fragment). 16 files; a split is core sweep (11) then outline (5).
