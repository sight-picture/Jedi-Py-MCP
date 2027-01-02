# restart-server-history-guidance — Distinguish a Pyright restart from workspace eviction

**row:** `restart-server-history-guidance` · **pri:** `Low` · **size:** `S` · **verified:** `f7df0b13b8efd46cf2f1544f300f3bb635975ba0`

## Anchors

- `docs/adr/0022-rope-ignores-workspace-configuration.md:21`
- `changelog.d/changed-breaking-rope-workspace-settings.md:1`

## Acceptance

- [ ] Verify the loaded workspace retains Rope history on restart_server and correct both migration statements. Preserve the separate process restart and eviction guidance.

## Evidence

- L0 · pre-existing · P2 · I5. The ADR and changelog tell clients to expect history loss on restart_server. On f7df0b1 tool_registry.py:1653 restarts only Pyright, consistent with docs/tool-reference.md:145.
