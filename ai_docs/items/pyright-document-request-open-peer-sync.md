# pyright-document-request-open-peer-sync — Hover/references requests do not resync other open documents

**row:** `pyright-document-request-open-peer-sync` · **pri:** `Low` · **size:** `M`

## Anchors

- `src/python_refactor_mcp/backends/pyright_lsp.py:865`
- `src/python_refactor_mcp/tools/search/_helpers.py:49`

## Acceptance

- [ ] A test shows hover/references see a dependency edited on disk after it was opened.
- [ ] The cost per request is bounded (stat-gated, measured).

## Evidence

- Plan risk R1 of the pyright-diagnostics lane: deliberately excluded from PR #226 to keep scans linear.

## Notes

- Live remediation witness at implementation head `d75302ce8fbe1f8b2f20217200e8a052b839d600`: after on-disk edits to already opened peer documents, `mcp__python_analysis__find_references` for `scan_path_kind` returned `total_count: 2`, `source: pyright`, and `backend_failures: []`. It listed only `file_filter.py:46,86`, omitting direct peer calls at `outline.py:176` and `_helpers.py:141`. A `python_files` lookup also reported stale peer lines. The request path refreshes the queried document, so a healthy-looking result can silently omit changed peer callers. Pre-existing · L1 · P2 · I5. Verified the actual current call sites in the lane checkout.
