# scan-tools-reject-bom-files — Parse BOM files in the scan tools

**row:** `scan-tools-reject-bom-files` · **pri:** `Low` · **size:** `M` · **verified:** `0415ac86c2a2ed5d8de8407d68b958866f77db1f`

## Anchors

- `src/python_refactor_mcp/util/scan.py`
- `src/python_refactor_mcp/tools/search/_helpers.py`

## Acceptance

- [ ] A UTF-8 file with a BOM is scanned like any other file.

## Evidence

- Pre-existing · L2 · P2 · I5. The pyright-hints implementer saw dead_code_detection list a BOM file in scan_failures. Row bom-mishandled-edit-paths covers writers only.
