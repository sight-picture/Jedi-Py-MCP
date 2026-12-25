# write-tools-raw-decode-errors — Type decode errors on write tools

**row:** `write-tools-raw-decode-errors` · **pri:** `Low` · **size:** `L` · **verified:** `1f797d88bc3c0a95da9dc8426d3532bc1c4d1946`

## Anchors

- `src/python_refactor_mcp/tools/refactoring/format.py`
- `src/python_refactor_mcp/tools/refactoring/lint_fix.py`
- `src/python_refactor_mcp/tools/refactoring/helpers.py`
- `src/python_refactor_mcp/tools/refactoring/type_annotations.py`
- `src/python_refactor_mcp/tools/composite.py`

## Acceptance

- [ ] Each mutating or generating tool returns a typed error for a non-UTF-8 file and writes nothing.

## Evidence

- Pre-existing · L2 · P2 · I5. Source reading by the bulk-graph planner.

## Context

The five files share one missing decode handler, so one helper and one test shape cover them together.
