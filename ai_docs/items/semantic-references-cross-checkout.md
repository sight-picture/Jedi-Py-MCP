# semantic-references-cross-checkout — Avoid mixing declarations from parallel checkouts

**row:** `semantic-references-cross-checkout` · **pri:** `Low` · **size:** `S` · **verified:** `a1e4643635e4acb1173d4e8065b2a28df21a58f7`

## Anchors

- `src/python_refactor_mcp/tools/analysis/references.py:155`

## Acceptance

- [ ] Explain why a reference lookup in a linked checkout can include a declaration from another checkout of the same project. Distinguish editables, resolver context and result enrichment before changing filtering.
- [ ] Given two owned checkout fixtures and a working editable environment for the selected checkout, the combined lookup excludes the unrelated checkout declaration while retaining legitimate external declarations.

## Evidence

- Unknown origin · L2 · P2 · I5. Both implementation and independent review sessions observed a combined reference query for the converter at head `767393b743f95633d3df6e296fc6c06fc124a79d` return 18 references in the selected worktree and a stale declaration from the primary checkout, with `backend_failures: []`. The exact worktree source inventory and editable package path were verified independently.
- `tools/analysis/references.py` merges separately resolved backend locations. The source of the extra location is unverified. Existing worktree rows cover pytest imports, not semantic result attribution.
