# ADR 0026 — Refuse async function body inlining

Accepted 2027-01-02 under [ADR 0001](0001-public-contract-care.md).

## Context

When an async function returns `1`, Rope can replace `await f()` with
`await 1`. That expression compiles and raises `TypeError` at runtime.
Even a caller that omits `await` may rely on receiving a coroutine or
an async iterator for later use.

## Decision

Refuse to inline the body of any resolved `async def`, including async
methods and generators. Rope resolves the target from the cursor, so the
same rule applies to `inline_method`, `inline_variable` and
`inline_parameter` in preview and apply mode. A refused `inline_method`
or `inline_variable` step rolls back `refactor_transaction`.

## Migration

Keep the definition and its calls, or refactor manually to preserve when
the body runs and how callers await or iterate over its result. Local
variables, parameter defaults and synchronous callees inside async code
remain eligible for inlining.
