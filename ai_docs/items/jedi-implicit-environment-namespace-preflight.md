# jedi-implicit-environment-namespace-preflight — Apply local path policy during implicit Jedi environment discovery

**row:** `jedi-implicit-environment-namespace-preflight` · **pri:** `Medium` · **size:** `S` · **verified:** `a1e4643635e4acb1173d4e8065b2a28df21a58f7` · **deps:** `python-detect-venvpath-unc`

## Anchors

- `src/python_refactor_mcp/backends/jedi_backend.py:98`
- `src/python_refactor_mcp/backends/jedi_backend.py:789`

## Acceptance

- [ ] Jedi environment listing and implicit project environment selection follow the server's existing local path policy before probing ambient candidates.
- [ ] Supported local virtual environments, Conda environments, current-interpreter fallback, and concurrent callers keep their existing selection behavior.
- [ ] Use benign mock-only tests that record candidate handling without network or device access. Avoid process environment mutation for per-request policy.

## Evidence

- Pre-existing · L1–L2 · P2 · I5 for operator-controlled environments. Jedi can independently rediscover ambient interpreter candidates when listing environments or starting a project without an explicit environment, reintroducing probes avoided by the first-party interpreter utility.
- Current call sites construct a project without a validated explicit environment in the fallback and invoke Jedi's environment enumeration. Locked Jedi 0.20.2 implementation confirms its independent default and enumeration paths.
