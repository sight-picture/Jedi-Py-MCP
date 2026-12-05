# outline-dropped-document-errors — Report per-document outline failures

**row:** `outline-dropped-document-errors` · **pri:** `Low` · **size:** `S`

## Anchors

- `src/python_refactor_mcp/tools/navigation/outline.py`
- `tests/unit/test_navigation_tools.py`

## Acceptance

- [ ] A workspace outline with one successful symbol request and one failed request reports the backend failure through the existing typed contract.
- [ ] The shared symbol-fetch path also surfaces failures for explicit single-file and batch requests.

## Evidence

- Pre-existing, L2, P2, I5. The outline gather captures error objects from document-symbol requests, then drops them while assembling the result. A readable sibling can make the incomplete outline look complete.
