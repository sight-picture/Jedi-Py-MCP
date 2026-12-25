# folding-ranges-decode-failure — Survive non-UTF-8 files in folding ranges

**row:** `folding-ranges-decode-failure` · **pri:** `Low` · **size:** `S` · **verified:** `1f797d88bc3c0a95da9dc8426d3532bc1c4d1946`

## Anchors

- `src/python_refactor_mcp/tools/navigation/outline.py`

## Acceptance

- [ ] A non-UTF-8 file yields a typed error or a stated fallback from get_folding_ranges.

## Evidence

- Pre-existing · L2 · P2 · I5. Reached only if Pyright lacks foldingRange (support not checked).
