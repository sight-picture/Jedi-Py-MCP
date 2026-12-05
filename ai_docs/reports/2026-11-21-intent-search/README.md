# Jedi intent-search pilot — 2026-11-21

## November prototype

| Item | Finding |
|---|---|
| Layout | `intent_search` belongs to Jedi; local inference remains in the shared Ollama process, per operator instruction. |
| Quality | Qwen improves this small fixture over the same lexical candidate retriever: 6/10 successful queries versus 4/10. |
| Latency | Median 1,206.5 ms through MCP versus 347.5 ms for the lexical scan alone. Keep the added latency explicit. |
| Context | Savings attributable to the model are unproven. Limits explain most savings against broad existing-tool responses. |
| Measured deployment | Local, unmerged November prototype in `D:/Jedi-Py-MCP-intent-search`. |
| Recommendation | Continue the Ollama pilot. Broaden candidate coverage and evaluate held-out repositories before a default rollout. |

## Measurements

| Method | Queries with a relevant top-five result | Macro recall@5 | MRR@5 | Median elapsed |
|---|---:|---:|---:|---:|
| English sentence sent directly to `search_symbols` | 0/10 | 0 | 0 | Control only |
| Fixed keyword recipe using existing tools | 1/10 | 0.10 | 0.020 | 788.5 ms for four sequential calls |
| Same candidate pool, lexical ordering only | 4/10 | 0.40 | 0.258 | 347.5 ms, direct Python call |
| Same candidate pool, Qwen3.5 9B ordering | 6/10 | 0.60 | 0.525 | 1,206.5 ms, MCP call |

| Query | Lexical gold rank | Qwen gold rank | Candidate-pool gold rank |
|---|---|---|---|
| Project routing | absent | absent | absent |
| Interpreter detection | 4 | 1 | 4 |
| Network-path guard | 3 | 1 | 3 |
| Cancelled worker ownership | 1 | 4 | 1 |
| Safe backend errors | absent | absent | absent |
| Concurrent file writes; two accepted targets | absent / absent | 2 / 1 | 21 / 17 |
| Related-test selection | absent | 1 | 11 |
| Typing freshness | absent | absent | absent |
| Nested outline reconstruction | 1 | 1 | 1 |
| Merged symbol search | absent | absent | absent |

- Candidate pool covers relevant targets for six queries. Qwen surfaces targets in all six; it cannot repair the other four candidate misses.
- Qwen improves interpreter/network ordering and retrieves concurrent-write/related-test targets outside the lexical top five. It worsens the cancelled-worker target's ordering.
- All ten model calls report `ranked`; no model fallback, tool error or per-file scan failure occurred in the final run.
- Longest final intent call: 2,059 ms. Timing is one local pass with a resident model, not a cold-start or statistically powered throughput study.
- Local hardware: RTX 5070 Ti Laptop GPU, 12,227 MiB total. Ollama reports 5,862,210,928 bytes (5.46 GiB) model residency at an 8,192-token context. This is a residency snapshot, not measured peak allocation.
- Model: `qwen3.5:9b`, Q4_K_M, Ollama 0.40.16. Exact digest and environment are in `measurements.json`.

## Context accounting

| Response | Mean compact UTF-8 JSON bytes |
|---|---:|
| Existing keyword hits, deduplicated and capped to five after retrieval | 1,208.7 |
| Lexical top-five hits, including source excerpts and hashes | 3,628.5 |
| Intent tool payload, including excerpts, hashes and status metadata | 3,107.2 |
| Four existing keyword calls, full MCP envelopes | 76,554.8 |
| Intent call, full MCP envelope | 7,607.2 |

- Full envelopes include SDK text and structured representations. Frontier clients may consume them differently.
- The roughly 90% envelope reduction versus broad keyword calls combines filtering, fewer results, fewer calls and different schemas. Do not attribute it entirely to Qwen.
- The intent payload is about 14% smaller than lexical hits in this fixture, primarily because Qwen sometimes returns fewer than five hits. Equal result caps do not imply equal returned counts.
- A capped existing-symbol response is smaller than the intent payload. Source excerpts add useful context but also bytes.
- These are byte counts, not tokenizer measurements, frontier billing, completed-task accuracy or end-to-end context savings.

## Protocol and reproducibility

| Artifact | Location |
|---|---|
| Fixed ten queries and expected declarations | `benchmarks/intent-search-queries.json` |
| Replay driver | `scripts/benchmark_intent_search.py` |
| Compact results, exact declaration ranks and environment | `measurements.json` beside this report |
| Raw MCP payloads | `D:/.caches/jedi-intent/pilot-20261121/run-4/results.json` |
| Immutable source snapshot | `D:/.caches/jedi-intent/pilot-20261121/workspace`, archived from `ffa119d` |
| Validation log | `C:/Users/daryl/.codex/tmp/jedi-intent-20261121/root/ci-final.log` |

1. Freeze the pre-feature repository with `git archive`; exclude prototype source and benchmark labels from the searched workspace.
2. Validate each expected implementation against the AST before inference. Match file, declaration name and line; same-named wrappers do not count.
3. Start the actual MCP server over stdio in the `analysis` profile so both existing search tools are advertised.
4. Warm semantic lookup. Run the fixed queries, including two predeclared keyword strings per query, each through `search_symbols` and `project_search` with normal defaults.
5. Preserve call order, deduplicate existing hits, and score the first five. Also record later gold ranks; MRR@5 gives later ranks no credit.
6. Compare the deterministic lexical top five against Qwen ranking the same top-24 candidate pool. Gold labels and keyword recipes are never sent to the model.
7. Use temperature 0, seed 42, thinking disabled, 8,192 context tokens and at most 256 generated tokens. Require complete structured output containing only valid candidate IDs.

Replay from the worktree, with a new output directory:

```powershell
node C:/Users/daryl/.claude/scripts/validation-gate.mjs -- .venv/Scripts/python.exe scripts/benchmark_intent_search.py --workspace D:/.caches/jedi-intent/pilot-20261121/workspace --out D:/.caches/jedi-intent/pilot-20261121/replay-new
```

Limitations: ten authored questions from one repository; manually selected implementation labels and keyword recipes; no expert-agent baseline, embeddings, text-search baseline, held-out cross-repository set, cold-start study or frontier-agent task replay. The keyword recipe is reproducible but does not represent the best search strategy an agent could choose. Treat the lexical ablation as the clearest evidence of the model's incremental value.

Intermediate runs remain in the local cache. Run 1 had an invalid profile baseline and must not support comparisons. Runs 2/3 preceded correction of the filename heuristic that excluded production `test_impact.py`. Run 3 overlapped validation and must not support isolated latency claims. Run 4 follows the corrections and ran after CI completed. Queries, labels and model prompt were not tuned to these intermediate rankings.

## Current Windows pilot

- Both profiles advertise the read-only tool. Calls need a local Windows NTFS or ReFS workspace. Unsupported hosts receive `INTENT_SEARCH_UNSUPPORTED` before workspace resolution.
- Scan fresh Python declarations; exclude explicit test directories, dependency/build directories and `conftest.py`. Keep legitimate production names such as `test_impact.py`.
- Bind and walk a local volume through verified directory handles. Read regular single-link source handles up to 1 MiB. Return structured failures and source-authored locations, hashes and excerpts. Qwen supplies ordering.
- Restrict the configured endpoint to loopback HTTP, ignore proxy environment, refuse redirects and remote-model inventory entries. This assumes the local Ollama service and its inventory are trusted.
- Validate closed-set IDs, output length, completion status and context budget. Return explicit lexical fallback on unavailable or malformed inference. Propagate cancellation.
- Rebind the workspace while a share-delete handle pins its original identity. Independently verify each selected file identity and raw digest after inference. Invalidate changed selections. Returned names describe the observed source and can change after the call.
- Automated tests exercise real native filesystem operations, exact Python coordinates, mocked model responses, cancellation and both stdio profiles. The measurements above belong to the November prototype. The current native implementation has no live-model replay measurements.
- Historical November gate passed lint, changelog, formatting, Pyright, mypy, 1,436 unit/contract tests and 37 integration tests. One file-symlink test skipped for lack of privilege.
- Exposed and fixed the live-count guard incorrectly treating dated historical audit measurements as current-state documentation. Added regression coverage while preserving the historical snapshot.
- The shared directory enumeration repair shipped in [PR #235](https://github.com/sight-picture/Jedi-Py-MCP/pull/235) at `57e3247e40296fc643976a3961f2ba24e0d614af`. The intent pilot shares its exclusion and structured failure policy and lists directories through verified handles.
- Desktop worktree creation RPC stalled without a checkout/result; CLI creation succeeded. Global tooling defect tracked in claude-config PR #1702, `codex-create-worktree-rpc-no-result`.

## Packaging options for the later decision

| Layout | Advantages | Costs |
|---|---|---|
| Current: Jedi calls shared Ollama | Reuse installed weights and a resident model across Jedi/Roslyn/CI; independent model updates and inference-process failures. | Separate service dependency; contend for shared capacity; handle availability and request cancellation across a process boundary. |
| Jedi starts a private inference child process | One launcher can manage startup, readiness and shutdown while keeping native inference out of the MCP process. | Package/manage runtime and weights; own child lifetime, port/IPC, startup failures and GPU capacity. Shared reuse needs explicit design. |
| In-process native inference | Direct calls; one application lifetime; model behavior can be packaged with Jedi. | Validate Windows/CUDA native packaging, model redistribution and updates, cancellation and concurrent access. Each independent server instance may load its own weights; native faults can terminate the MCP process. |

Embedding does not itself improve search quality. Keep the model-provider boundary inside Jedi so this packaging decision can follow stronger retrieval evidence.
