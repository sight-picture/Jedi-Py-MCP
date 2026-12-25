# pyright-unused-hints-not-requested — Dead-code detection misses unused locals by default

**row:** `pyright-unused-hints-not-requested` · **pri:** `Medium` · **size:** `S` · **verified:** `a9f1e6696cf35d805a32ad88ebe78ce671791f6c`

## Anchors

- `src/python_refactor_mcp/backends/pyright_lsp.py:369`
- `tests/unit/test_pyright_lsp.py`

## Acceptance

- [ ] With default configuration, an unused local variable is reported by dead-code detection.
- [ ] A test fails on the current initialize capabilities.

## Evidence

- Pre-existing · L0 · P1 · I5. The client declares no `textDocument.publishDiagnostics.tagSupport`; Pyright then omits its "is not accessed" hints. Observed by the planner's real Pyright probe (2026-12-24), not re-run since.
- PR #254 removed the unused `publishDiagnostics` declaration; the fix re-adds that block with `tagSupport`.
