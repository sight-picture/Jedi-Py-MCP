# short-timeout-tests-flake — Short-timeout worker tests fail when a thread starts slowly

**row:** `short-timeout-tests-flake` · **pri:** `Low` · **size:** `S` · **verified:** `810b0dce4abdcfb60b1a036f7742ffb31ab4dd5e`

## Anchors

- `tests/unit/test__threading.py:235`
- `tests/unit/test_workspace_lease.py:619`

## Acceptance

- [ ] Both tests pass with every submitted job delayed 0.2 s, without sleeps or wider timeouts.

## Evidence

- Pre-existing · L2 · P2 · I5. With a delayed thread start both fail on main before and after #261.
