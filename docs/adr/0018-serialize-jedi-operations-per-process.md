# ADR 0018 Run Jedi operations one at a time per process

Date 2026-12-25

Status Accepted

## Context

Jedi is not thread-safe: its `Script` docstring says so, and its caches, recursion limits and parso's `parser_cache` are module-level state. Each Jedi call ran on the event loop's shared default pool, so two requests, in one workspace or in two, ran Jedi at the same time. An abandoned worker (ADR 0013) kept running beside the next one.

## Decision

- One process-wide `ThreadPoolExecutor(max_workers=1)` in `jedi_backend.py` runs every operation of every `JediBackend`, first in first out. `JediBackend._run` is the single dispatch point.
- Policy is **wait**, as in ADR 0016: a later call queues behind the running one, and the wait counts against `JEDI_OPERATION_TIMEOUT_SECONDS`. A timed-out or cancelled call keeps later ones queued until its worker returns. A queued call whose caller has left is skipped.
- The executor is never shut down: it belongs to no workspace, and interpreter exit joins its thread.
- `JediBackend.initialize()` stays on the event loop thread: it builds a `Project` and at most a per-instance environment subprocess, and touches no shared Jedi cache.

## Consequences

- Concurrent Jedi requests queue, so a queued one can reach the timeout. `list_environments` holds the thread while it probes interpreters.
- A stuck Jedi call makes later Jedi calls in every workspace time out until it returns. Pyright and rope do not use this thread. What a caller does with a Jedi timeout depends on the tool: some report it as an error or a backend failure, and some Jedi fallbacks swallow it and return an empty or unknown result.
- A queued call whose caller has left holds its workspace lease until the thread reaches it (ADR 0013), so a stuck Jedi call can delay the shutdown of another evicted workspace.

## Rejected

- One executor per backend: calls of two workspaces would still overlap on the shared state.
- `asyncio.Lock` and `threading.Lock` inside the default pool: rejected for the reasons in ADR 0016.

## Migration

Python-internal. The MCP tool names, parameters, accepted input and error types are unchanged, so this is not a breaking change.
