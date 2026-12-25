# deep-source-parser-crash — Deeply nested source kills the server inside cst.parse_module

**row:** `deep-source-parser-crash` · **pri:** `Medium` · **size:** `M` · **verified:** `810b0dce4abdcfb60b1a036f7742ffb31ab4dd5e`

## Anchors

- `src/python_refactor_mcp/tools/search/structural.py:200`

## Acceptance

- [ ] A deeply nested file (about 3000-term concatenation or elif chain) does not terminate the server process; the file is reported as a per-item failure.
- [ ] Every other in-process LibCST parse of workspace files is checked for the same crash.

## Evidence

- Pre-existing · L2-L3 · P2 · I5. Stack overflow in the native parser; no `except` can catch it. Reproduced by a plan reviewer (2026-12-25) with `structural_search`; not re-run by the coordinator. One reviewer rated it P0-class availability.
