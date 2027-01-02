# inline-default-breaks-call-sites — Keep inline_parameter call sites valid

**row:** `inline-default-breaks-call-sites` · **pri:** `Medium` · **size:** `M`

## Anchors

- `src/python_refactor_mcp/backends/rope_backend.py`

## Acceptance

- [ ] Other-module call sites import the inlined default, and a `f(*x)` call is not rewritten to change meaning; otherwise refuse.

## Evidence

- Pre-existing · L2 · P1 · I5. From the first rope-param planner; not re-run.

## Notes

2027-01-02. Gated real Rope preview bacbb04, both tools. With K=5 and f(a=K,b=4), consumer importing only f receives f(K). With a=7, x=(1,), f(*x) becomes f(7,*x), changing (1,4) to (7,1). Cold-reviewed option checks each mapping before copying, refusing names in copied expressions and argument unpacking. Awaiting D8 approval including the effect on safe same-module cases. Non-inline unpacking is tracked separately.

2027-01-02 operator approved narrow typed refusals where necessary to prevent unsafe refactorings, with ADR and migration notes and review before merge. Approval does not cover blanket restrictions on otherwise safe inputs. The broader proposal above remains undecided.
