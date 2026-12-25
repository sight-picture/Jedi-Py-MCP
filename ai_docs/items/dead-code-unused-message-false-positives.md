# dead-code-unused-message-false-positives — Stop reporting other diagnostics as dead code

**row:** `dead-code-unused-message-false-positives` · **pri:** `Medium` · **size:** `S` · **verified:** `0415ac86c2a2ed5d8de8407d68b958866f77db1f`

## Anchors

- `src/python_refactor_mcp/tools/search/dead_code.py`

## Acceptance

- [ ] A type error whose message only mentions a name containing "unused" is not reported as dead code.

## Evidence

- Pre-existing · L1 · P2 · I5. Seen by the pyright-hints implementer: reportArgumentType errors in tool_registry.py appear as dead symbols.
