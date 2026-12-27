# intent-benchmark-runner — Expose the existing intent benchmark

**row:** `intent-benchmark-runner` · **pri:** `Low` · **size:** `S` · **verified:** `e0583131e221efcf50d8f61923e373673dd3e6b2`

## Anchors

- `justfile`
- `tests/unit/test_intent_benchmark_metrics.py`

## Acceptance

- [ ] The self-documenting runner exposes the existing benchmark with explicit required workspace/output arguments and preserves its defaults and output contract; verify recipe argument transport and help discovery without running model inference in routine CI.

## Evidence

- doc-audit 2026-12-26: L1 / pre-existing / P2 / I5. Canonical runner coverage requires discovered development commands; scanner reports scripts/benchmark_intent_search.py unreferenced by the runner, workflows, living docs or other script helpers.
- `scripts/benchmark_intent_search.py:209` already accepts required --workspace/--out and optional --server-source/--cases; benchmark queries are in benchmarks/intent-search-queries.json.

## Context

- Add a small recipe for the existing script; do not invent a benchmark or inference service.
- Change only justfile unless implementation evidence forces a prerequisite; the existing script is evidence, not a requested edit target.
- Operator approved filing on 2026-12-26; choose the explicit recipe interface in its implementation plan.
