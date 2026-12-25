# pyright-gate-scans-worktrees — Keep worktrees out of the Pyright gate

**row:** `pyright-gate-scans-worktrees` · **pri:** `Low` · **size:** `S` · **verified:** `05bdfc450c39acdf5e585ef6bd247ffc22cbd782`

## Anchors

- `pyrightconfig.json`

## Acceptance

- [ ] With several worktrees present, the pyright step checks only the primary checkout sources and takes about as long as without them.

## Evidence

- Pre-existing · L0 · P2 · I5. Observed 2026-12-25: stopped after more than 10 minutes; the same gate in a detached worktree finished. Cause unknown. A first guess (the exclude list replaces the dot-folder default) is wrong: the worktree-tests planner found Pyright 1.1.414 still excludes dot folders. Reproduce and time it before changing config.
