# extract-class-private-member-mangling — Keep private members working in extract_class

**row:** `extract-class-private-member-mangling` · **pri:** `Medium` · **size:** `S` · **verified:** `0415ac86c2a2ed5d8de8407d68b958866f77db1f`

## Anchors

- `src/python_refactor_mcp/tools/refactoring/class_extraction.py`

## Acceptance

- [ ] extract_class on a private field plus a method that uses it produces code that runs, or refuses before writing.

## Evidence

- Pre-existing · L2 · P1 · I5. Reproduced by the converter-names planner (2026-12-25): the moved method mangles to the new class and get() raises AttributeError.
