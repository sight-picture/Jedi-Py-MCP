# jedi-overlapping-workers — Jedi calls can run concurrently on process-wide state

**row:** `jedi-overlapping-workers` · **pri:** `Medium` · **size:** `M` · **verified:** `a9f1e6696cf35d805a32ad88ebe78ce671791f6c` · **deps:** `rope-timeout-zombie-concurrent-calls`

## Anchors

- `src/python_refactor_mcp/backends/jedi_backend.py`
- `src/python_refactor_mcp/backends/_threading.py`
- `tests/unit/test_jedi_backend.py`

## Acceptance

- [ ] Two Jedi calls never run at the same time in one server process, across all workspaces.
- [ ] A timed-out or cancelled Jedi call keeps later calls queued until its worker finishes, and a queued caller that left never runs.
- [ ] A deterministic test fails on the current shared-pool dispatch.

## Evidence

- Pre-existing · L1 · P2 · I5. Every `run_in_thread` call in `jedi_backend.py` dispatches to the shared default pool. Jedi documents itself as not thread-safe (`jedi/api/__init__.py` Script docstring, `jedi/cache.py` header), and its state is process-wide.
- Found by the plan for `rope-timeout-zombie-concurrent-calls`, which covers only the per-backend Rope case; a process-wide unit is a separate fix.
