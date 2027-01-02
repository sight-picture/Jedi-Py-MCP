# abandoned-worker-delays-process-exit — An abandoned worker thread can delay process exit

**row:** `abandoned-worker-delays-process-exit` · **pri:** `Low` · **size:** `M`

## Anchors

- `src/python_refactor_mcp/backends/_threading.py:98`
- `src/python_refactor_mcp/__main__.py:89`

## Acceptance

- [ ] A test or probe shows server stop completes within a bound while a worker is stuck.
- [ ] The strategy is recorded in ADR 0013 or a successor.

## Evidence

- Raised by the PR #225 cold review: ADR 0013 scopes its claim to shutdown_all, process exit is unaddressed and pre-existing.

## Notes

2027-01-02, ab28774. L2 pre-existing P2 I5. A machine-gated subprocess probe cancelled a RopeBackend._dispatch caller after the worker started waiting on stdin. After close() and asyncio.run returned, the child was still alive after two seconds and exited 0 only on releasing the worker. The dedicated pool at rope_backend.py:842,905-906 joins at interpreter exit, not during loop shutdown. Also check jedi_backend.py:45 and intent.py:505,528. ADR 0016 requires a begun write to finish. Awaiting operator scope for bounded read shutdown versus retaining the full requirement.

2027-01-02 operator decision supersedes the pending question above. Keep the full row blocked pending a safe design. Preserve ADR 0016 write completion and the full shutdown requirement. A read-only subset does not close this row.
