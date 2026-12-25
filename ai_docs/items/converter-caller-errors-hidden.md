# converter-caller-errors-hidden — Converter input errors reach the caller as a generic backend failure

**row:** `converter-caller-errors-hidden` · **pri:** `Medium` · **size:** `M` · **verified:** `0176ecf8181a60c4d3e592a70dde9964890c8d5d`

## Anchors

- `src/python_refactor_mcp/tools/refactoring/typed_dict_conversion.py:320`
- `src/python_refactor_mcp/tools/refactoring/class_extraction.py:208`
- `src/python_refactor_mcp/tool_runtime.py:384`

## Acceptance

- [ ] A caller mistake (name already exists, unsupported return shape, method without self) reaches the MCP caller with its reason, as a tool input error.
- [ ] Every same-mechanism check in the converter tools is covered; a test asserts the caller-visible message through the tool boundary.

## Evidence

- Pre-existing · L1 · P2 · I5. These checks raise `BackendError`; `_translate_backend_error` replaces the text with a stable generic message. Source reading only.
