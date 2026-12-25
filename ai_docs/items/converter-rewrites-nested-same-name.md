# converter-rewrites-nested-same-name — Rewrite only the targeted definition

**row:** `converter-rewrites-nested-same-name` · **pri:** `Critical` · **size:** `M` · **verified:** `05bdfc450c39acdf5e585ef6bd247ffc22cbd782`

## Anchors

- `src/python_refactor_mcp/tools/refactoring/dataclass_conversion.py`
- `src/python_refactor_mcp/tools/refactoring/typed_dict_conversion.py`
- `src/python_refactor_mcp/tools/refactoring/pydantic_conversion.py`

## Acceptance

- [ ] Each converter changes only the definition it was asked for; a nested same-named class or method stays byte-identical, with a test per converter.

## Evidence

- Pre-existing · L2 · P0 · I3. Probed 2026-12-25: convert_to_dataclass also decorates a User class nested in a function; convert_to_typeddict re-annotates method K.f sharing a function name. superclass.py uses the same depth check (source reading only).
