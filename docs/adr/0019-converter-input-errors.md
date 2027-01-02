# ADR 0019 Converter refusals are tool input errors

Date 2026-12-25

Status Accepted

## Context

The converter tools raised `BackendError` when they refused the caller's request or source (name already bound, unsupported source shape, method without `self`). The tool boundary replaces a `BackendError` message with a generic summary, so the caller never saw the reason.

## Decision

- A refusal caused by the arguments or the source raises `ToolInputError`; the message names the reason and the parameter and carries no raw Pyright output.
- Internal invariants and failed backend evidence (incomplete reference lookup, a source that changed during planning, an unreadable file for reasons other than missing or non-UTF-8) stay `BackendError`.
- Covers the seven converter tools, their preflight and `src/python_refactor_mcp/util/cst_apply.py`.
- `cst_apply` is shared, so parse and read errors also change for `docstring_sync`, the `rename_symbol` preflight, `fix_circular_imports`, `structural_replace` and `security_autofix`.
- `convert_function_to_method` refuses a generic target class by name; it failed before with an unrelated internal message.

## Migration

No input changes validity. Clients that matched or retried on `BACKEND` for these failures must match `INVALID_INPUT` and correct the request or source. A parse failure reads `Failed to parse <file> as Python source (line N, column M)`; the parser excerpt is no longer included.
