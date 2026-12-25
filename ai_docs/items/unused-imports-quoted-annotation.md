# unused-imports-quoted-annotation — Count quoted annotations as import use

**row:** `unused-imports-quoted-annotation` · **pri:** `Low` · **size:** `S` · **verified:** `0415ac86c2a2ed5d8de8407d68b958866f77db1f`

## Anchors

- `src/python_refactor_mcp/tools/metrics/unused.py`

## Acceptance

- [ ] An import referenced only inside a string annotation is not reported as unused.

## Evidence

- Pre-existing · L1 · P2 · I5. Reproduced by the pyright-hints planner: from pathlib import Path with def f(x: "Path").
