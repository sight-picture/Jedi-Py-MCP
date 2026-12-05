# dependency-graph-decode-failure — Keep the readable dependency graph after a decode failure

**row:** `dependency-graph-decode-failure` · **pri:** `Low` · **size:** `S`

## Anchors

- `src/python_refactor_mcp/tools/metrics/dependencies.py`
- `tests/unit/test_dependency_metrics.py`

## Acceptance

- [ ] A scan with one invalid UTF-8 Python file preserves the graph of readable files and records a sanitized per-file failure.
- [ ] Coupling metrics preserve the failure metadata and circular-import apply refuses the incomplete graph before writing.

## Evidence

- Pre-existing, L2, P2, I5. The per-file loop catches filesystem and syntax errors. A `UnicodeDecodeError` from `read_text` escapes and discards the rest of the tolerant result.
