# inline-untyped-errors-on-edge-headers — Raise typed errors for inline edge cases

**row:** `inline-untyped-errors-on-edge-headers` · **pri:** `Low` · **size:** `M` · **verified:** `1f797d88bc3c0a95da9dc8426d3532bc1c4d1946`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] inline_parameter and inline_method on a BOM file or a `f(**d)` call succeed or raise ToolInputError naming the reason.

## Evidence

- Pre-existing · L2 · P2 · I5. Nothing is written. A BOM file with code before the def also raises an untyped RopeError on introduce and inline (PR #270 review).
