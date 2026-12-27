# ADR 0015 Server-owned sanctioned-root boundary

Date 2026-11-18

Status Accepted design (operator, 2026-11-18); implementation remains tracked by `sanctioned-roots-core`, `sanctioned-roots-multi-project-rename`, `sanctioned-roots-workspace-selection` and `sanctioned-roots-output-dir` in [the backlog](../../ai_docs/backlog.md). This ADR describes the approved target contract, not a claim that the boundary is deployed.

## Context

Argument-driven marker discovery can select unrelated projects; being known to the registry does not authorize access. `multi_project_rename` can open additional Rope projects and write there, while ADR 0006 deliberately left previously authorized roots outside its workspace-containment decision.

The design follows Roslyn-Backed-MCP's server-owned boundary (its ADR 0002, security path-validation policy, filesystem-boundary setup and environment-variable reference). It adopts this server's prefix without sibling-worktree expansion; those are external provenance, not Jedi documentation paths.

## Evidence at acceptance

These observations are historical evidence from 2026-11-18, head `1f06813`; recheck the affected code before implementing.

| Concern | Observation |
|---|---|
| Client roots | No roots/list request or handler; set_roots received only the CLI root |
| Known roots | CLI root plus marker-discovered auto roots; discovery conferred no authority |
| Boundary ordering | String path checks preceded backend resolution; identifier/containment validation followed backend startup, lease and selection |
| output_dir | Already confined to the selected workspace through resolve_workspace_dir / validate_workspace_path in `src/python_refactor_mcp/util/shared.py`; retain it |
| Links | Path.resolve followed symlinks/junctions for paths and roots |
| Client behavior | Roots sent by Claude Code, Codex or Gemini were unverified and irrelevant because the server did not request them |
| Relative entries | Resolve against server startup directory; test clients starting outside the project |

## Decision

Every call-supplied path the server reads or writes must resolve inside a sanctioned root. Refuse outside paths before opening a file/project, starting backends, taking a lease or selecting a workspace.

### Configuration and discovery

| Item | Approved contract |
|---|---|
| Setting | `PYTHON_REFACTOR_MCP_SANCTIONED_ROOTS`; os.pathsep-delimited (`;` Windows, `:` elsewhere), read once at startup |
| Relative roots | Resolve once against startup directory; `.` allowed. Missing/non-directory entries cause a startup error naming the setting |
| Empty/unset | Deny every path; no startup-directory fallback. Path-less server_status and list_environments keep working |
| Example configuration | When implemented, `docs/setup.md` explicitly sets `"."` for repository-scoped registration |
| Client roots | Build nothing; do not request them. Any later support may select/narrow within server roots, never widen |
| Marker discovery | Walk only inside the containing sanctioned root; no marker before boundary means the sanctioned root becomes the workspace |
| Visible root source | server_status reports marker or sanctioned_root per live workspace |
| Expansion | None, including sibling/worktree expansion; outside worktrees need explicit sanction |
| CLI workspace_root | Pre-warm hint only. Outside/empty roots: start server, skip pre-warm, emit one condition-specific stderr line, refuse path calls |
| Status | Report sanctioned_roots as configured: bool and count: int; never disclose paths |

Sanction the project root when its configuration should apply. With sanctioned `D:/repo/pkg` and a project file only at `D:/repo`, the workspace becomes the subdirectory and the parent configuration is not read.

### Path comparison and scope

1. Reject UNC/device-namespace strings first (ADR 0011).
2. Resolve path and roots through every symlink/junction; append a missing tail to its resolved existing ancestor.
3. Compare whole components using os.path.normcase; case-insensitive on Windows, and `D:/repo2` is outside `D:/repo`.
4. A link escaping the root is outside. Beyond resolution, the check performs no filesystem operation; refusals are identical for existing and missing paths.

The boundary covers **call arguments**, not backend-internal interpreter, site-packages, typeshed, Pyright files or import-resolution reads. At apply, recheck every resolved write path: piece B covers multi-project rename; piece C covers single-workspace write tools.

### Four answers and ordering

| Original issue | Approved answer |
|---|---|
| multi-project-rename-roots | Validate every additional_roots entry before any Project opens; registry knowledge is insufficient. Remove additional_roots from the path-like allowlist in `tests/unit/test_error_boundary.py`; this is the first live write guard |
| workspace-selection-authorized-roots | Select only inside sanctioned roots; startup for project A does not authorize unrelated project B |
| output-dir-anchorless-boundary | Retain workspace confinement and add sanction checking. Refuse relative escapes, absolute paths inside roots but outside the workspace, and absolute output_dir when no workspace can be determined; no fallback |
| implicit-workspace-unlocked-window | Validate parameters, check roots, resolve root purely and validate workspace containment, then start backends, lease and select. Validation/root resolution has no workspace side effects |

Invalid parameters plus an unsanctioned path yield `INVALID_INPUT`; valid parameters plus an unsanctioned path yield `SANCTIONED_ROOT`. Both leave the registry unchanged; moving validation before backend resolution corrects the acceptance-time ordering defect.

### Refusal contract

Use `SanctionedRootError(ToolInputError)`, distinct code `SANCTIONED_ROOT`, surfaced like `AMBIGUOUS_WORKSPACE`. Messages contain parameter labels/list indexes only: no supplied/configured path or existence hint.

| Case | Exact message |
|---|---|
| No roots | [SANCTIONED_ROOT] No sanctioned roots are configured, so every path is refused. Set PYTHON_REFACTOR_MCP_SANCTIONED_ROOTS (entries delimited by the OS path separator) and restart the server. |
| Outside | [SANCTIONED_ROOT] The path in parameter <label> is outside the sanctioned roots. Add its root to PYTHON_REFACTOR_MCP_SANCTIONED_ROOTS and restart the server. |

Tests pin the different opening sentences, path-free content and setting name.

## Operator rulings (2026-11-18)

1. Keep output_dir workspace confinement; sanction checking only narrows it.
2. Empty roots or an outside CLI root do not stop startup: skip pre-warm, stderr once, status visible, path calls refused.
3. Stop marker discovery at the sanctioned root and show root_source; sanctioning a subdirectory can change which configuration applies.
4. Build no client-roots support.

## Regression requirements

Observe each relevant test failing before implementation and passing after its piece; the table is a required test list, not recorded execution evidence.

| Piece | Required behavior |
|---|---|
| A | Setting `.` resolves against startup cwd even outside the project |
| A | Link from a sanctioned root to outside is refused |
| A | Windows case-insensitive match; repo2 not inside repo; existing/missing refusals identical |
| A | Exact messages differ, disclose no paths and name the setting |
| B | Outside additional_roots with apply=true refuses before Project/file opens or writes |
| B | Apply-time outside changed path refuses without writes |
| C | Unsanctioned project refuses without backend startup or registry change |
| C | Empty roots refuse every path call with the not-configured message |
| C | Empty-root startup skips pre-warm, emits one stderr line; status configured=false/count=0; first call refuses |
| C | Outside CLI root has the corresponding outside-roots startup/status/refusal shape |
| C | Invalid parameter wins over unsanctioned path without workspace side effects |
| C | Outside client root grants no authority |
| C | Sanctioned subdirectory ignores parent project config; root_source=sanctioned_root |
| D | Relative output_dir escape refuses |
| D | Absolute output_dir inside sanctioned roots but outside call workspace refuses |
| D | Absolute output_dir without determinable workspace refuses |

## Migration on implementation

Each shipped breaking piece needs a `changed-breaking-*` fragment.

- Configure the setting in client server env: `"."` for repo scope or `D:/repos` for user scope; empty means denied. Multi-repo registrations must configure roots or every path call refuses.
- Outside call paths and multi-project additional roots become invalid; client roots remain unused.
- Sanction the project root to retain parent project/Pyright configuration; status explains the selected root source.
- Outside/empty-root CLI startup stays connected with one stderr line, but path calls refuse until configured.
- Residual limits: backend-internal reads are outside the boundary; apply-time rechecks cover only the named tools and do not claim to eliminate all link races.

## Work order

Each piece must be correct and independently mergeable; dependencies A -> B -> C -> D remain in the backlog. Once prerequisites exist, B is the first enforcing piece because it guards writes.

| Piece / current row | Content | Original issues replaced |
|---|---|---|
| A / sanctioned-roots-core | Root loader, shared containment primitive, error and tests; no tool enforces it yet | None |
| B / sanctioned-roots-multi-project-rename | Additional-root guard, write recheck, remove allowlist exception | multi-project-rename-roots |
| C / sanctioned-roots-workspace-selection | Validation ordering, selection, bounded marker discovery, CLI/status, setup example | workspace-selection-authorized-roots; implicit-workspace-unlocked-window |
| D / sanctioned-roots-output-dir | Sanction check layered on existing output_dir confinement | output-dir-anchorless-boundary |

The A/B/C placement decision recorded in the current backlog remains an operator gate; this documentation condensation does not resolve it.

## References

- [ADR 0001](0001-public-contract-care.md): public contract-care.
- [ADR 0004](0004-signature-operation-validation.md): refuse unless every occurrence is accounted for.
- [ADR 0006](0006-nested-path-boundary.md): workspace containment.
- [ADR 0011](0011-reject-unc-and-device-paths.md): network/device paths.
- Roslyn-Backed-MCP boundary decision and refusal-remedy discussion: external acceptance-time provenance; no new cross-project work assigned.
