# tool-input-errors-hidden-non-converter — Show caller errors from other tools

**row:** `tool-input-errors-hidden-non-converter` · **pri:** `Medium` · **size:** `M` · **verified:** `05bdfc450c39acdf5e585ef6bd247ffc22cbd782`

## Anchors

- `src/python_refactor_mcp/tools/refactoring/docstrings.py`
- `src/python_refactor_mcp/tools/refactoring/circular_imports.py`
- `src/python_refactor_mcp/tools/search/structural.py`

## Acceptance

- [ ] Each caller-mistake refusal in the listed tools reaches the caller as INVALID_INPUT with its reason, leaking no internal detail.

## Evidence

- Pre-existing · L1 · P2 · I5. Source reading; also format.py, lint_fix.py, type_annotations.py, rename.py, navigation/outline.py (check ADR 0017), tool_registry.py, rope_backend.py RopeError refusals and util/diff.py edit ranges.
