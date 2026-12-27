# runner-operand-preservation — Preserve caller-supplied runner arguments

**row:** `runner-operand-preservation` · **pri:** `Medium` · **size:** `S` · **verified:** `e0583131e221efcf50d8f61923e373673dd3e6b2`

## Anchors

- `justfile:71`
- (new) `tests/unit/test_runner_operands.py`

## Acceptance

- [ ] A workspace path containing spaces reaches the server as one unchanged argument; cover the same argument-preservation behavior for each caller-supplied recipe operand found in the sweep, with the regression red before the fix.

## Evidence

- doc-audit 2026-12-26: L0 / pre-existing / P1 / I5. `just --dry-run run 'C:/workspace with space/project'` emits `.venv/Scripts/python.exe -m python_refactor_mcp C:/workspace with space/project`, splitting a valid workspace into multiple CLI arguments.
- The runner interpolates workspace, version, target_python and machine-validation target into shell source. Literal repository-owned variables are review inputs, not automatically injection defects.

## Context

- Fix the shared shell-operand mechanism across affected recipes using the smallest design that preserves exact argument values in the configured shells; no new runner abstraction is requested.
- Do not execute reinstall/release operations during argument-transport tests; use a recording executable/fixture.
- Operator approved filing on 2026-12-26; executable runner edits are a separate implementation task.
