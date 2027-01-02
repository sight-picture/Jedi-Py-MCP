# introduce-parameter-call-description — Correct the advertised edit scope

**row:** `introduce-parameter-call-description` · **pri:** `Low` · **size:** `M` · **verified:** `7cb20beab9443d10bc70c250b60009281f3767df`

## Anchors

- `src/python_refactor_mcp/tool_registry.py:1074`
- `docs/tool-reference.md:89`
- `src/python_refactor_mcp/backends/rope_backend.py:711`
- `tests/contract/test_mcp_protocol.py`

## Acceptance

- [ ] Verify a preview including an external caller. Match the MCP description and reference to the actual edit locations and default handling.

## Evidence

- L0 · pre-existing · P1 · I5. Discovery promises updates to all calls. The parameter introduction path constructs a definition and body edit without a caller rewrite, so clients can expect omitted edits. See _introduce_parameter_changes on 723143e.
