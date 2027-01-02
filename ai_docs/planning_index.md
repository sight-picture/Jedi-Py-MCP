# Planning Index
<!-- purpose: Routing index for planning docs and next-step answers. -->
<!-- scope: in-repo -->

## Agent contract

- Default scope: unnamed scope = in-repo; do not open cross-project material unless explicitly requested.
- In-repo read order: `backlog.md`. This repository has no additional active roadmap or triage layer.
- Cross-project context: no local ecosystem router exists; use only explicitly named external context.
- MUST: planning files carry scope tags; plan-bearing files also carry artifact and status markers.
- MUST: cross-project/reference files carry the canonical scope banner.
- MUST (reachability): every active plan/roadmap and every directory in the active plans area is reachable from this index, at any depth; retired run trees have no blanket exemption.
- MUST NOT: duplicate roadmap content or mix scopes within a routing-table section.
- Archived sweep trees are historical; marker reconciliation belongs to the reconcile-plans workflow. Do not infer live status from an old completion claim.

## Next-step protocol

1. User named NO specific repo / adapter / ecosystem / integration / cross-repo term -> scope = in-repo -> read `ai_docs/backlog.md` -> STOP. Do not open cross-project material.
2. User named another repo / adapter / ecosystem / integration / cross-repo work -> scope = cross-project -> use only explicitly named external context; there is no local ecosystem router.
3. Both scopes named -> answer each as a separate question; do not merge into one recommendation.

## Routing

| Scope | If you are answering... | Open first | Then |
|---|---|---|---|
| in-repo | Next step or local follow-up | `backlog.md` | `workflow.md`, `architecture.md` as needed |
| cross-project | Named repo, adapter, ecosystem or integration | Explicitly named external context | Keep its work separate from in-repo work |
| reference | Commands, architecture, tests, tool surface | `runtime.md`, `architecture.md`, `references/testing.md` | `domains/python-refactor/reference.md`, `procedures/release-handoff.md`, `prompts/deep-review-refactor.md` |

## Maintenance

- Keep this index routing-only.
- Register every new active plan and plan directory; add scope, artifact and status markers.
- Use a separate ecosystem group if cross-project documents are introduced; none currently exist.
- AGENTS delegates next-step routing here; do not duplicate the protocol there.
