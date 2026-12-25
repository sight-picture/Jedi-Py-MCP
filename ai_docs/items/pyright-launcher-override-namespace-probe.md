# pyright-launcher-override-namespace-probe — Avoid eager sibling inference for an explicit Pyright launch

**row:** `pyright-launcher-override-namespace-probe` · **pri:** `Low` · **size:** `S` · **verified:** `a1e4643635e4acb1173d4e8065b2a28df21a58f7`

## Anchors

- `src/python_refactor_mcp/backends/pyright_lsp.py:319`
- `tests/unit/test_pyright_lsp.py`

## Acceptance

- [ ] An inferred sibling interpreter cannot be probed or selected ahead of an already selected, working configured Python interpreter.
- [ ] Preserve supported explicit launcher behavior and intended fallback order. Require operator approval before a new policy on allowed launcher locations.
- [ ] Use ordinary local fixtures and mocked probe/spawn operations to pin the preference and fallback.

## Evidence

- Pre-existing · L1–L2 · P2 · I5. Startup constructs the complete candidate list before launching. An absolute launcher override probes for an inferred sibling Python and prepends it to the already-configured Python. A working configured interpreter therefore does not prevent the unnecessary probe or the launch of a different interpreter.
