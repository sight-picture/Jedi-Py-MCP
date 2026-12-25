# createstub-survives-cancellation — Stop createstub when the call is cancelled

**row:** `createstub-survives-cancellation` · **pri:** `Low` · **size:** `S` · **verified:** `258c8c9b34025a452db06285f2a0a71f23b970c9`

## Anchors

- `src/python_refactor_mcp/tools/analysis/type_stubs.py`

## Acceptance

- [ ] Cancelling create_type_stubs ends the subprocess, with a test.

## Evidence

- Pre-existing · L2 · P2 · I5. Source reading; only TimeoutError kills it.
