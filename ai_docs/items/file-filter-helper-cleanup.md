# file-filter-helper-cleanup — Resolve each test-filter root once

**row:** `file-filter-helper-cleanup` · **pri:** `Low` · **size:** `M`

## Anchors

- `src/python_refactor_mcp/util/file_filter.py`
- `src/python_refactor_mcp/tools/search/_helpers.py`
- `src/python_refactor_mcp/tools/metrics/test_map.py`
- `src/python_refactor_mcp/tools/analysis/test_impact.py`

## Acceptance

- [ ] A sweep resolves its test-filter root once and preserves existing per-file classification results.

## Evidence

- PR #207 identified the helper cleanup. PR #235 removed the search pass-through. The remaining loops pass their root to `is_test_file`, which resolves it again per candidate.
