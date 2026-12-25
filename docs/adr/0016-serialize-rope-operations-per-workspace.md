# ADR 0016 Run rope operations of one workspace one at a time

Date 2026-12-25

Status Accepted

## Context

A rope `Project` is not thread-safe. Each rope call ran on the event loop's shared default pool, so two requests on one workspace ran on the same project at once. An abandoned worker (ADR 0013) widened this: a timed-out or cancelled call kept running beside the next one. `RopeBackend.close()` ran on the loop thread and closed the project under a running worker, which `shutdown_all` (ADR 0010) reaches by design.

## Decision

- Each `RopeBackend` owns one `ThreadPoolExecutor(max_workers=1)`. Every operation that touches the project, the AutoImport cache or the change stack runs there, first in first out. `run_in_thread` takes a required `executor` argument (`None`: the loop's default pool).
- Policy is **wait**: a later call queues behind the running one. The wait counts against `ROPE_OPERATION_TIMEOUT_SECONDS`. A queued call whose caller has left is skipped, so an abandoned write that had not started is never applied.
- State is read inside the operation, not when it is requested. `change_signature` plans, corrects and writes in one operation, so no other write lands between its preview and its full-file apply. It writes nothing when its caller timed out or was cancelled before the write began (`caller_abandoned`); a begun write finishes.
- `close()` marks the backend closed, queues the close on the operation thread and returns. New and still-queued operations raise `RopeError`. The running one finishes first. A failed close is logged.
- `shutdown_all` still does not wait for holders (ADR 0010). The deferred close needs no event loop, so it runs even when the loop is gone; interpreter exit joins the operation thread.

## Consequences

- A stuck rope operation makes later rope calls on that workspace time out until it returns. Other workspaces, Jedi and file work are unaffected.
- `close()` of an idle backend completes shortly after it returns, not before.
- Jedi operations run one at a time per process on a separate thread (ADR 0018).

## Rejected

- `asyncio.Lock` released from the worker's done-callback: a deferred close would ride a loop callback that never runs once the loop closes.
- `threading.Lock` inside the default pool: queued waiters would hold shared pool threads, so one stuck rope operation could starve Jedi and file work.
- Refusing a concurrent call with a typed error: ordinary concurrent requests would newly fail.
- Draining in `shutdown_all`: rope operations have no hard bound, so teardown could hang (ADR 0010, ADR 0013).

## Migration

Python-internal. The MCP tool names, parameters and accepted input are unchanged, so this is not a breaking change. `RopeBackend.apply_edits` is removed; `RopeBackend.change_signature` requires `correct_edits`; `run_in_thread` requires `executor`.
