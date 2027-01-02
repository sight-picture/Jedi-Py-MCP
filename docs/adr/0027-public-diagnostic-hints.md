# ADR 0027 Include Pyright hints in public diagnostics

Date 2027-01-02

Status Accepted

## Context

The backend discarded Pyright hints before the public tools could filter or count them. As a result, `severity_filter="hint"` always returned an empty list and workspace summaries omitted files with only hints.

## Decision

`get_diagnostics` includes hints by default for a single file, a file list and a workspace scan. The hint filter selects only those entries. Hints follow the same source ordering, code suppression and limit rules as other diagnostics.

`get_workspace_diagnostics` counts hints in each file's `hint_count` and `total_count`. A file with only hints now contributes to the overall file count and can shift page boundaries. Internal consumers such as post-edit checks retain their previous filtering. Dead-code detection still classifies hints separately.

## Migration

For a single severity, set `severity_filter` on `get_diagnostics`. To reproduce the previous default list, omit `limit`, discard entries with `severity="hint"`, then apply the limit locally. Limiting first can displace a later error.

For the previous workspace summary, fetch all pages and retain any `scan_failures`. Subtract each file's `hint_count` from its `total_count`, reset its `hint_count` to zero and remove files whose adjusted total is zero. Recompute the overall `total_count` from the remaining files before applying the offset and limit locally.
