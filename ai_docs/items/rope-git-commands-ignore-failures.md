# rope-git-commands-ignore-failures — Report failed git moves and deletes

**row:** `rope-git-commands-ignore-failures` · **pri:** `Medium` · **size:** `S` · **verified:** `05bdfc450c39acdf5e585ef6bd247ffc22cbd782`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] A move, undo or delete whose git command fails is reported as a failure and leaves a stated state.

## Evidence

- Pre-existing · L1 · P1 · I5. Probed: undo of module_to_package printed "fatal: pathspec did not match", reported ok and left mod/ behind.
