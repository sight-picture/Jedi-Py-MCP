# typeddict-literal-field-identity — Preserve exact TypedDict field keys

**row:** `typeddict-literal-field-identity` · **pri:** `Medium` · **size:** `S` · **verified:** `c06a46386c9fef7f4ba2d3df586a6f7f8717e4de`

## Anchors

- `src/python_refactor_mcp/tools/refactoring/typed_dict_conversion.py:125`
- `src/python_refactor_mcp/tools/refactoring/typed_dict_conversion.py:278`
- `tests/unit/test_semantic_converters.py`

## Acceptance

- [ ] For an ordinary literal dictionary accepted by the MCP converter, the generated TypedDict's fields exactly match its literal string keys.
- [ ] Cover distinct keys that are equivalent as normalized Python identifiers and a private-looking key, alongside existing ordinary fields.
- [ ] Preserve existing accepted keys unless an operator-approved contract change is recorded. Verify the generated source through the real converter and a benign local fixture.

## Evidence

- Pre-existing · L2 · P1 · I5. The converter checks literal strings and emits them as class-form field identifiers. Python can normalize or mangle those identifiers. The returned dictionary retains its exact keys, while generated annotations can rename a field or collapse two fields.
- A gated language-level witness during identifier planning verified both effects. The proposed lexical centralization preserves the existing acceptance policy and is independent of emission.
