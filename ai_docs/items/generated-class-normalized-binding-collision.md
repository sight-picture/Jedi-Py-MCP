# generated-class-normalized-binding-collision — Detect generated class name collisions in Python's binding space

**row:** `generated-class-normalized-binding-collision` · **pri:** `Medium` · **size:** `M` · **verified:** `c06a46386c9fef7f4ba2d3df586a6f7f8717e4de`

## Anchors

- `src/python_refactor_mcp/tools/refactoring/typed_dict_conversion.py:290`
- `src/python_refactor_mcp/tools/refactoring/class_extraction.py:157`
- `tests/unit/test_semantic_converters.py`
- `tests/unit/test_refactoring_tools.py`

## Acceptance

- [ ] A generated class name that collides with an existing binding under Python's normalization is detected before apply in both confirmed converter paths. Preserve noncolliding names and the documented error behavior.
- [ ] Map other generated binding checks that consume raw CST names. Cover any confirmed same mechanism without changing literal-data key identity.
- [ ] Exercise ordinary generated classes and a collision with a compatibility-spelled source binding through the supported tool paths.

## Evidence

- Pre-existing · L2 · P1 · I5. Python binds normalized class names. The TypedDict converter and class extraction compare requested names with raw CST binding spellings, so an accepted name can pass collision checking and bind over an equivalent existing name.
- Source review and benign Python language witnesses confirmed the binding rule. Literal dictionary key preservation is a separate emission defect.
