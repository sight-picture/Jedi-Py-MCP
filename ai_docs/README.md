# AI Docs Index
<!-- purpose: Routing index for agent references, reusable prompts and retained work artifacts. -->

Bootstrap order: `../AGENTS.md`. Use the task map below for selective loading.

## Read by task

| Task | Read first |
|---|---|
| Next step / local open work | `planning_index.md`, then `backlog.md` |
| Source layout and entry points | `architecture.md` |
| Build, test, run, lint, package | `runtime.md`; human prerequisites in `../docs/setup.md` |
| Session workflow / closure | `workflow.md`, `../CI_POLICY.md` |
| Tools, profiles and examples | `domains/python-refactor/reference.md` |
| Tests and fixtures | `references/testing.md` |
| Release / reinstall | `procedures/release-handoff.md` |
| Explicit cross-project request | Named external context; no local ecosystem router |

## Top-level anchors

| Document | Purpose |
|---|---|
| [architecture.md](architecture.md) | Source Code Map, entry points, runtime flow and backend roles |
| [backlog.md](backlog.md) | Open rows and canonical links to every current item detail |
| [planning_index.md](planning_index.md) | Scope-sensitive next-step router |
| [workflow.md](workflow.md) | Branch/worktree/PR workflow and batched backlog closure |
| [runtime.md](runtime.md) | Environment, runner, configuration and distribution facts |

## Cross-cutting references

| Document | Purpose |
|---|---|
| [Domain reference](domains/python-refactor/reference.md) | Complete catalog, bounded profiles, workflows and model fields |
| [MCP checklist](domains/python-refactor/mcp-checklist.md) | MCP quality checks and prompt-triple format |
| [Tool prompt-bank index](domains/python-refactor/tool-prompt-bank/README.md) | Navigation/analysis, refactoring and search/metrics prompt files |
| [Testing](references/testing.md) | Test layout, fixtures and behavioral validation |
| [Python tooling](references/tooling/python.md) | Interpreter/runtime tooling |
| [MCP best-practices index](references/mcp_best_practices/README.md) | Four topic references and their scope |

## Procedures

| Document | Purpose |
|---|---|
| [Release handoff](procedures/release-handoff.md) | Repeatable release and operator handoff steps |

## Reusable prompts

| Document | Purpose |
|---|---|
| [Deep review](prompts/deep-review-refactor.md) | Code review/refactoring and MCP behavior audit |
| [Remediation addenda](prompts/backlog-sweep-addenda.md) | Legacy repo-specific automation facts pending canonical fact staging |

## Archive

Independent investigations remain until explicit same-target supersession; deletion requires approval. Rotating audit output retains the latest three runs.

| Document | Purpose |
|---|---|
| [Upgrade eligibility](reports/upgrade-eligibility-2026-05-27.md) | Independent historical dependency investigation |
| [Intent-search report](reports/2026-11-21-intent-search/README.md) | Prototype measurements, companion data and limits |
| [June tools audit](audits/20260619-2130/02_mcp_tools.md) | Point-in-time tool audit |
| [September surface detection](audits/20260923-2310/_surfaces.md) | Audit launch and environment facts |
| [September inventory](audits/20260923-2310/01_inventory_mcp.md) | MCP surface inventory |
| [September tools](audits/20260923-2310/02_mcp_tools.md) | Tool findings |
| [September resources](audits/20260923-2310/03_mcp_resources.md) | Resource findings |
| [September prompts](audits/20260923-2310/04_mcp_prompts.md) | Prompt findings |
| [September schemas](audits/20260923-2310/05_mcp_schemas.md) | Schema findings |
| [September manifest](audits/20260923-2310/06_mcp_manifest.md) | Manifest findings |
| [September parity](audits/20260923-2310/07_mcp_parity.md) | Profile/catalog parity findings |
| `archive/plans/` | Three historical trees; entry points and closure provenance are indexed by backlog Refs |

## Related root files

- `../AGENTS.md`: bootstrap and measured Validation runtime.
- `../CLAUDE.md`: Claude import.
- `../CI_POLICY.md`: merge and validation policy.
- `../.github/copilot-instructions.md`: implementation quality/safety.
- `../.cursor/rules/operational-essentials.md`: reminder layer.
- Keep scratch/session artifacts in the session's absolute scratchpad outside the repository.
- Update this index when agent docs change; use linked sub-indexes and backlog detail pointers rather than duplicate content.
