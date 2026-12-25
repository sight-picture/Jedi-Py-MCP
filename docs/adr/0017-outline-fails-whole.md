# ADR 0017 `get_symbol_outline` fails whole

Date 2026-12-25

Status Accepted

## Context

`get_symbol_outline` fetched the document symbols of every target file, collected the exceptions with the results and then dropped them. A file that timed out, could not be decoded or hit a programming error was simply absent, and the readable siblings made the outline look complete (`total_count`, `truncated=false`). `SymbolOutlineResult` has no failure field.

## Decision

- If any file's symbols cannot be read, the call raises that file's error (the first in target order) after every fetch has finished. This covers the workspace, `directory`, `file_paths` and `file_path` forms, which share one path.
- The error is raised unchanged: `ToolInputError` reaches the caller verbatim, a `BackendError` is redacted to its code and failure id at the MCP boundary, and any other exception propagates.
- Cancellation propagates.

## Rejected

- A `scan_failures` field on `SymbolOutlineResult`: a caller that does not read it still takes a partial outline for a complete one, and it changes the result shape for every caller.
- Returning the readable files and logging the rest: indistinguishable from a complete outline (ADR 0014).

## Consequences

- One non-UTF-8 file, or one file that exceeds the per-request timeout, fails the whole workspace or directory outline, after every file was fetched.
- A redacted backend error does not name the failing file; the caller has to find it (below).

## Migration

Handle the new error. To get an outline of the remaining files:

1. `get_workspace_diagnostics(directory=X)`: `scan_failures` lists unreadable files. Outline the rest with `file_paths`.
2. Still failing (`scan_failures` cannot show a file that only fails the symbol request): call `get_symbol_outline(file_paths=<half>)`, halve each failing half until one file remains, then outline the others with `file_paths`.
