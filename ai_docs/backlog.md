# Backlog

<!-- purpose: Open work only. Slim-index format — triage in the table, implementation detail in items/<id>.md. Sync rows on ship. -->
<!-- scope: in-repo -->

<!-- 2026-06-19: shipped cand-server-status, cand-security-autofix, changelog-tool-count-drift, cand-structural-replace (+RCE fix), change_signature annotation restore. -->
<!-- 2026-07-08: doc-audit filed 2 new rows (backend-fallback-swallowed-exceptions, dead-code-symbol-scan-silent-drop); Refs updated for the 20260527T205134Z plan archival. -->


## Agent contract

| | |
|---|---|
| **Scope** | This file lists unfinished work only. It is not a changelog. |
| **MUST** | Remove or update backlog rows when work ships; do it in the same PR or an immediate follow-up. Closing a row also deletes its `ai_docs/items/<id>.md` — use `/close-backlog-rows`, which does both atomically. |
| **MUST** | End implementation plans with a final todo: `backlog: sync ai_docs/backlog.md`. |
| **MUST** | Use stable, kebab-case `id` values per open row. |
| **MUST** | Keep the `do` cell **slim** — a bold title + one concrete next deliverable + `[type: …]` + `[source: …]` tags (≤~250 chars). Enough to triage, not to implement. |
| **MUST** | Spill implementation detail (`Anchors:`, acceptance criteria, long-form evidence) to `ai_docs/items/<id>.md` for any **code-touching row**, and point the `detail` cell at it. Seed it from the doc-audit template at `~/.claude/skills/doc-audit/templates/items.md`. Pure-prose rows (Defer rationale, decision notes) may stay inline with `detail: —`. |
| **MUST** | Set `size` per row: `S` (≤1 prod file) / `M` (2–4 prod files) / `L` (>4 prod files or >1 regression shape). `L` is a **split-candidate** — split it into per-slice children before planning against it. >3 test files is also a split-candidate. |
| **MUST** | Keep `deps` to backlog row ids or `—` (`none` ≡ `—`). A dep id matching a live open row = this row is blocked; an id absent from the backlog = satisfied (open-work-only). |
| **MUST NOT** | Add `Completed`, `Shipped`, `Done`, `History`, or `Changelog` sections. Git is the archive. |
| **MUST NOT** | Leave done items in the open table. |
| **MUST NOT** | Inline `Anchors:`/acceptance/multi-line evidence in a code-touching row's `do` cell, or add `### <id>` body sections per item. The slim row + its `items/<id>.md` are the canonical pair. |

## Standing rules

<!-- Ongoing practices, not deletable work items. -->

- **Reprioritize on each audit pass.** Stale priority order is a finding.
- **Keep rows planner-ready.** A row is ready when an agent can read it cold and start a plan: a clear title + next deliverable in the `do` cell, the live anchors in `items/<id>.md`.
- **Replace stale umbrella rows with concrete follow-ons** before planning against them.
- **Detail lives in `items/<id>.md`, evidence in referenced reports** — not in this file. The `do` cell carries the title + next step only; the detail file carries anchors + acceptance + a one-line evidence summary plus the report path.
- **Weak-evidence flag.** When a row's signal is thin (single retro session, self-audit only, etc.) say so explicitly in the `do` cell ("Weaker evidence — N until external session reproduces").
- **Priority tiers:** Critical > High > Medium > Low > Defer.
- Best-practices reference: `ai_docs/references/mcp_best_practices/README.md`.
- See `workflow.md` → **Backlog closure** for close-in-PR expectations.

---

## Critical

<!-- Production-breaking or blocking work. Empty section is fine; keep the header. -->

| id | pri | deps | do | size | detail |
|----|-----|------|----|------|--------|
| `rope-multi-project-history-loses-root` | Critical | — | **BLOCKED: D8 approval for history format and replay policy.** **Preserve project identity in Rope undo** — Keep restart from redirecting writes to unrelated files. [type: bug] [source: remediate-20261216] | S | items/rope-multi-project-history-loses-root.md |
| `converter-rewrites-nested-same-name` | Critical | — | **Rewrite only the targeted definition** — Converters also rewrite nested definitions that share the name. [type: bug] [source: remediate-20261225] | M | items/converter-rewrites-nested-same-name.md |
| `redo-overwrites-outside-edits` | Critical | — | **Refuse redo over outside edits** — redo_refactoring can overwrite a file edited after the undo. [type: bug] [source: remediate-20261225] | S | items/redo-overwrites-outside-edits.md |

## High

| id | pri | deps | do | size | detail |
|----|-----|------|----|------|--------|
| `inline-parameter-keeps-parameter` | High | — | **Make inline_parameter match its contract** — The parameter stays although the docstring and docs say it is removed. [type: bug] [source: remediate-20261225] | M | items/inline-parameter-keeps-parameter.md |

## Medium

| id | pri | deps | do | size | detail |
|----|-----|------|----|------|--------|
| `bom-mishandled-edit-paths` | Medium | — | **BLOCKED: Rope history and public-coordinate decisions.** **Preserve UTF-8 BOM across edits and writes** — Keep logical edit coordinates and round-trip source bytes. [type: bug] [source: remediate-20261117] | L | items/bom-mishandled-edit-paths.md |
| `worktree-tests-import-primary-checkout` | Medium | — | **Worktree tests import the primary checkout's code** — the editable install points at the primary src, so lane tests need PYTHONPATH=<worktree>/src; pin the package to the tree under test and fail when it imports elsewhere. [type: bug] [source: remediate-20261117] | M | items/worktree-tests-import-primary-checkout.md |
| `sanctioned-roots-core` | Medium | — | **BLOCKED: operator decision on A/B/C placement.** **Build sanctioned-root primitives** — Add the startup loader, shared containment check and SANCTIONED_ROOT error. [type: debt] [source: remediate-20261117] | M | items/sanctioned-roots-core.md |
| `sanctioned-roots-multi-project-rename` | Medium | sanctioned-roots-core | **multi_project_rename write guard (piece B, the live write risk)** — Check every additional_roots entry against the sanctioned roots before any Project opens, re-check each changed path at apply; drop the allow-list entry. [type: bug] [source: remediate-20261117] | M | items/sanctioned-roots-multi-project-rename.md |
| `sanctioned-roots-workspace-selection` | Medium | sanctioned-roots-multi-project-rename | **Workspace selection inside sanctioned roots, validate-then-select order (piece C)** — Select workspaces only inside sanctioned roots, bound the marker walk, reorder the boundary (params, roots, then select), handle startup and server_status. [type: bug] [source: remediate-20261117] | L | items/sanctioned-roots-workspace-selection.md |
| `generated-output-inventory-errors` | Medium | — | **Detect incomplete generated-output inventories** — Require typed failure for denied subtrees before stub publication or Rope split inventory validation. [type: bug] [source: remediate-20261204] | M | items/generated-output-inventory-errors.md |
| `dependabot-python-changelog` | Medium | — | **Supply release notes for automated Python updates** — Provide a valid maintenance fragment for grouped Dependabot uv PRs while preserving the material-change gate. [type: bug] [source: remediate-20261216] | M | items/dependabot-python-changelog.md |
| `generated-class-normalized-binding-collision` | Medium | — | **Detect generated class binding collisions** — Compare generated and existing class binding names under Python normalization before applying changes. [type: bug] [source: remediate-20261216] | M | items/generated-class-normalized-binding-collision.md |
| `change-signature-bypasses-change-stack` | Medium | — | **Record change_signature in the change stack** — Its apply path writes directly, so rollback probably misses it. [type: bug] [source: remediate-20261224] | S | items/change-signature-bypasses-change-stack.md |
| `deep-source-parser-crash` | Medium | — | **Survive deeply nested source** — The native parser overflows the stack and takes the server down. [type: bug] [source: remediate-20261225] | M | items/deep-source-parser-crash.md |
| `extract-class-private-member-mangling` | Medium | — | **Keep private members working in extract_class** — A moved method using a private field raises AttributeError at run time. [type: bug] [source: remediate-20261225] | S | items/extract-class-private-member-mangling.md |
| `dead-code-unused-message-false-positives` | Medium | — | **Stop reporting other diagnostics as dead code** — Any message containing "unused" becomes a high-confidence item. [type: bug] [source: remediate-20261225] | S | items/dead-code-unused-message-false-positives.md |
| `introduce-parameter-body-match-unchecked` | Medium | — | **Check introduce_parameter body matches** — Rope body matching and the default are not verified. [type: bug] [source: remediate-20261225] | M | items/introduce-parameter-body-match-unchecked.md |
| `inline-async-writes-wrong-await` | Medium | — | **Refuse or fix inlining async functions** — Inline writes await on a plain value. [type: bug] [source: remediate-20261225] | S | items/inline-async-writes-wrong-await.md |
| `inline-default-breaks-call-sites` | Medium | — | **Keep inline_parameter call sites valid** — Inlined defaults are not imported and star calls are reordered. [type: bug] [source: remediate-20261225] | M | items/inline-default-breaks-call-sites.md |
| `rope-git-commands-ignore-failures` | Medium | — | **Report failed git moves and deletes** — rope runs git mv and git rm and ignores the exit code. [type: bug] [source: remediate-20261225] | S | items/rope-git-commands-ignore-failures.md |
| `tool-input-errors-hidden-non-converter` | Medium | — | **Show caller errors from other tools** — Caller refusals raised as backend errors lose their reason. [type: bug] [source: remediate-20261225] | M | items/tool-input-errors-hidden-non-converter.md |
| `apply-edits-not-undoable` | Medium | — | **Make ordinary applies undoable** — undo_refactoring cannot undo an apply made outside a change stack. [type: bug] [source: remediate-20261225] | M | items/apply-edits-not-undoable.md |

## Low

| id | pri | deps | do | size | detail |
|----|-----|------|----|------|--------|
| `bl-0052` | Low | — | **get_diagnostics file_paths has no per-file failure channel** — file_paths stays sequential fail-fast; add per-file failure reporting (output-contract decision). CancelledError propagation done (#226, #228). [type: bug] [source: backlog-remediate-20260926T234845Z] | S | items/bl-0052.md |
| `bl-0053` | Low | — | **Silent limit/offset guards unreachable after schema bounds** — reject or share the backend `limit > 0` / `offset > 0` branches bl-0018 made MCP-unreachable. [type: refactor] [source: backlog-remediate-20260926T234845Z] | M | items/bl-0053.md |
| `error-boundary-swallows-resolution-error` | Low | — | **Stop swallowing WorkspaceResolutionError; derive PATH_PARAMS** — fix _require_single_workspace swallow; derive contract-test PATH_PARAMS from live schemas. [type: refactor] [source: remediate-20261117] | S | items/error-boundary-swallows-resolution-error.md |
| `pure-file-tools-start-backends` | Low | — | **Pure file/AST tools start language backends** — about 20 tools do _ = get_current_backends() for AST-only work; give them the root-only workspace mode (follows diff-preview-root-only scaffold). [type: debt] [source: remediate-20261117] | M | items/pure-file-tools-start-backends.md |
| `real-registry-ctx-test-helper-spies` | Low | — | **_real_registry_ctx spies get_backends** — the test helper never runs real registry initialization, so 'real registry' tests overclaim: add a real-init seam or rename/limit the claims. [type: debt] [source: remediate-20261117] | S | items/real-registry-ctx-test-helper-spies.md |
| `rope-signature-override-and-kwonly-gaps` | Low | — | **change_signature changes the whole override family or refuses** — pass in_hierarchy, refuse differing shapes, assignment rebinds and unresolvable bases; ctors stay per-class; table in item. [type: bug] [source: remediate-20261117] | L | items/rope-signature-override-and-kwonly-gaps.md |
| `test-error-boundary-split` | Low | — | **Split test_error_boundary.py by concern** — tests/unit/test_error_boundary.py is about 1300 lines mixing path scoping, workspace resolution and registry-backed cases over heavy MagicMock registries: split by boundary concern with shared fixtures. [type: debt] [source: remediate-20261117] | S | items/test-error-boundary-split.md |
| `active-tool-profile-import-time` | Low | — | **Discover the tool profile at build time** — Tool profile read at import time; see the item file. [type: debt] [source: remediate-20261117] | S | items/active-tool-profile-import-time.md |
| `worktree-editable-install-shadows-src` | Low | — | **Make worktree test runs import their own src** — Worktree pytest runs test the primary checkout; see the item file. [type: debt] [source: remediate-20261117] | S | items/worktree-editable-install-shadows-src.md |
| `stale-server-py-doc-pointers` | Low | — | **Repoint docs naming server.py as the registration layer** — Stale registration-layer pointers; see the item file. [type: debt] [source: remediate-20261117] | S | items/stale-server-py-doc-pointers.md |
| `test-mcp-protocol-server-rebuild` | Low | — | **Share built servers in contract tests** — Server rebuilt per contract test; see the item file. [type: debt] [source: remediate-20261117] | S | items/test-mcp-protocol-server-rebuild.md |
| `registry-tests-unmatched-release` | Low | — | **Registry tests acquire leases they never release** — Pair every get_backends in test_workspace_registry.py with a release (fixture or try/finally) so tests model finished requests; about 19 acquires versus 2 releases today. [type: debt] [source: remediate-20261117] | S | items/registry-tests-unmatched-release.md |
| `ruff-format-drift` | Low | — | **ruff format flags 81 files repo-wide; CI gates only 5** — Decide: run ruff format over the tree and gate it in the justfile, or document why only the converter files are gated; today 81 files would be reformatted. [type: debt] [source: remediate-20261117] | M | items/ruff-format-drift.md |
| `newline-handling-duplicates` | Low | — | **Newline normalisation copied across writers** — reuse one public helper (diff._normalize_newlines) in cst_apply and docstrings; make format and lint_fix write via write_atomic_if_unchanged like the other writers. [type: debt] [source: remediate-20261117] | L | items/newline-handling-duplicates.md |
| `path-resolve-triple-copy` | Low | — | **directory resolve-or-default logic copied three times** — Extract one helper for resolving an optional directory against the workspace root and use it in diagnostics, search and outline; outline also adds an is_dir check. [type: debt] [source: remediate-20261117] | M | items/path-resolve-triple-copy.md |
| `structural-search-abandoned-scan-threads` | Low | — | **structural_search fans out unbounded to_thread scans** — structural.py gathers one asyncio.to_thread per candidate file with no concurrency bound and abandons them on cancel; bound the fan-out and make cancellation stop queued work. [type: bug] [source: remediate-20261117] | S | items/structural-search-abandoned-scan-threads.md |
| `type-stubs-abandoned-move` | Low | — | **create_type_stubs can abandon a shutil.move mid-mutation** — type_stubs.py runs shutil.move in asyncio.to_thread; a cancel abandons the thread mid-move; shield it or run it to completion. [type: bug] [source: remediate-20261117] | S | items/type-stubs-abandoned-move.md |
| `abandoned-worker-delays-process-exit` | Low | — | **Abandoned worker threads can delay process exit** — asyncio.run's executor shutdown joins a stuck rope worker: bound it or use a daemon-thread strategy. [type: bug] [source: remediate-20261117] | M | items/abandoned-worker-delays-process-exit.md |
| `python-files-blocking-walk` | Low | — | **Keep Python discovery from blocking requests** — Move the synchronous workspace traversal off the event-loop thread or bound it. [type: debt] [source: remediate-20261117] | M | items/python-files-blocking-walk.md |
| `scan-open-documents-left-open` | Low | — | **Tolerant scans leave the documents they opened open** — get_workspace_diagnostics and dead_code_detection use close_opened=False, so every scan grows the Pyright open set until restart; reuse the PR #228 scan ownership to close what they opened. [type: bug] [source: remediate-20261117] | M | items/scan-open-documents-left-open.md |
| `venv-sync-blocked-by-live-mcp` | Low | — | **uv sync cannot run beside the repo's MCP servers** — runtime.md's uv sync recreates .venv held by the live servers and fails half-deleted; give a non-destructive sync and a venv-drift check (declared dep missing, e.g. pytest-xdist). [type: debt] [source: remediate-20261117] | S | items/venv-sync-blocked-by-live-mcp.md |
| `integration-tests-skip-silently-without-venv` | Low | — | **Integration tests skip silently without .venv** — conftest skips when .venv is absent (always in a worktree) and test-integration.ps1 falls back to PATH python; use sys.executable or fail loudly. [type: bug] [source: remediate-20261117] | S | items/integration-tests-skip-silently-without-venv.md |
| `sanctioned-roots-output-dir` | Low | sanctioned-roots-workspace-selection | **output_dir sanctioned-root check on top of workspace confinement (piece D)** — Keep resolve_workspace_dir confinement to the call workspace and add the sanctioned-root check; refuse an absolute output_dir with no determinable workspace. [type: bug] [source: remediate-20261117] | M | items/sanctioned-roots-output-dir.md |
| `semantic-references-cross-checkout` | Low | — | **Avoid mixing declarations from parallel checkouts** — Attribute combined reference locations to the correct workspace and preserve legitimate external declarations. [type: bug] [source: remediate-20261216] | S | items/semantic-references-cross-checkout.md |
| `short-timeout-tests-flake` | Low | — | **Make short-timeout worker tests independent of thread start** — Two tests fail under a slow start. [type: test] [source: remediate-20261225] | S | items/short-timeout-tests-flake.md |
| `hierarchy-followup-stale-positions` | Low | — | **Keep hierarchy item positions valid across resync** — A concurrent resync can shift text under them. [type: bug] [source: remediate-20261225] | S | items/hierarchy-followup-stale-positions.md |
| `jedi-fallback-swallows-errors` | Low | — | **Report Jedi fallback failures** — A timeout or error returns an empty or unknown result instead of a failure. [type: bug] [source: remediate-20261225] | M | items/jedi-fallback-swallows-errors.md |
| `diagnostic-hint-severity-always-empty` | Low | — | **Settle the advertised hint severity** — get_diagnostics documents hints but never returns one. [type: bug] [source: remediate-20261225] | M | items/diagnostic-hint-severity-always-empty.md |
| `unused-imports-quoted-annotation` | Low | — | **Count quoted annotations as import use** — find_unused_imports reports an import used only in a quoted annotation. [type: bug] [source: remediate-20261225] | S | items/unused-imports-quoted-annotation.md |
| `dead-code-omits-unused-bindings` | Low | — | **Report the other unused binding kinds** — Dead code adds only removable local variables from Pyright hints. [type: enhancement] [source: remediate-20261225] | M | items/dead-code-omits-unused-bindings.md |
| `scan-tools-reject-bom-files` | Low | — | **Parse BOM files in the scan tools** — AST scans decode utf-8 and fail on a byte order mark. [type: bug] [source: remediate-20261225] | M | items/scan-tools-reject-bom-files.md |
| `server-diagnostics-differ-from-pyright-cli` | Low | — | **Explain extra errors from server diagnostics** — get_diagnostics over src returns about 110 errors while pyright reports none. [type: bug] [source: remediate-20261225] | S | items/server-diagnostics-differ-from-pyright-cli.md |
| `inline-untyped-errors-on-edge-headers` | Low | — | **Raise typed errors for inline edge cases** — BOM or star-unpacking cases fail with misleading errors. [type: bug] [source: remediate-20261225] | M | items/inline-untyped-errors-on-edge-headers.md |
| `folding-ranges-decode-failure` | Low | — | **Survive non-UTF-8 files in folding ranges** — The AST fallback raises a raw decode error. [type: bug] [source: remediate-20261225] | S | items/folding-ranges-decode-failure.md |
| `write-tools-raw-decode-errors` | Low | — | **Type decode errors on write tools** — A non-UTF-8 file raises a raw UnicodeDecodeError. [type: bug] [source: remediate-20261225] | L | items/write-tools-raw-decode-errors.md |
| `ast-byte-offsets-used-as-columns` | Low | — | **Convert AST byte offsets to columns** — Non-ASCII text earlier on a line shifts reported ranges. [type: bug] [source: remediate-20261225] | M | items/ast-byte-offsets-used-as-columns.md |
| `jedi-context-keyword-column` | Low | — | **Report the name column in get_context** — The AST fallback reports the def keyword column. [type: bug] [source: remediate-20261225] | S | items/jedi-context-keyword-column.md |
| `splitlines-ast-line-mismatch` | Low | — | **Split lines the way ast counts them** — A form feed makes line indexes disagree with AST positions. [type: bug] [source: remediate-20261225] | M | items/splitlines-ast-line-mismatch.md |
| `pyright-gate-scans-worktrees` | Low | — | **Keep worktrees out of the Pyright gate** — just ci in the primary checkout runs pyright for over ten minutes. [type: bug] [source: remediate-20261225] | S | items/pyright-gate-scans-worktrees.md |
| `history-files-affected-empty` | Low | — | **Report affected files in history** — get_refactoring_history always returns an empty files list. [type: bug] [source: remediate-20261225] | S | items/history-files-affected-empty.md |
| `history-operations-skip-pyright-notify` | Low | — | **Tell Pyright about history writes** — Commit, rollback, undo and redo do not notify Pyright. [type: bug] [source: remediate-20261225] | S | items/history-operations-skip-pyright-notify.md |
| `rope-apply-flattens-mixed-newlines` | Low | — | **Keep mixed line endings on apply** — A rope apply rewrites a mixed-ending file with one ending. [type: bug] [source: remediate-20261225] | S | items/rope-apply-flattens-mixed-newlines.md |
| `rope-skips-unlistable-folders` | Low | — | **Fail when rope cannot list a folder** — Rename and move skip an unlistable folder and report success. [type: bug] [source: remediate-20261225] | S | items/rope-skips-unlistable-folders.md |
| `createstub-survives-cancellation` | Low | — | **Stop createstub when the call is cancelled** — The stub subprocess keeps running after cancellation. [type: bug] [source: remediate-20261225] | S | items/createstub-survives-cancellation.md |
| `type-stub-publication-errors-untyped` | Low | — | **Type stub publication errors** — A full or denied stub root raises a raw OSError. [type: bug] [source: remediate-20261225] | S | items/type-stub-publication-errors-untyped.md |
| `close-serialization-test-leaks-close` | Low | — | **Isolate the rope close serialization test** — A previous test late close() lands in its patch and fails it. [type: bug] [source: remediate-20261225] | S | items/close-serialization-test-leaks-close.md |

## Defer

<!-- Explicitly parked. Record WHY in the `do` cell. -->

| id | pri | deps | do | size | detail |
|----|-----|------|----|------|--------|
| `cand-find-cyclic-imports` | Defer | — | **Dedicated cycle report — parked as redundant** — `get_module_dependencies` already returns cycles; unblock only if per-edge provenance (file:line:col per import) is added as a real delta. [type: enhancement] [source: candidate-proposal] | S | items/cand-find-cyclic-imports.md |
| `rope-python314-deprecations` | Defer | — | **Rope Python 3.14 deprecations — parked upstream** — latest 1.14.0 emits project, AutoImport UTC, and libutils warnings; unblock on an upstream release or API-removal deadline. [type: reliability] [source: session-20260829] | M | items/rope-python314-deprecations.md |

## Refs

- `ai_docs/workflow.md` — execution flow and backlog closure rules
- `ai_docs/architecture.md` — current system architecture
- `ai_docs/items/` — per-row implementation detail (Anchors/Acceptance/Evidence); seed new files from `~/.claude/skills/doc-audit/templates/items.md`
- `ai_docs/references/mcp_best_practices/README.md` — MCP design reference
- `CI_POLICY.md` — merge gating policy
- `audit-reports/application-brainstorm.md` — not-yet-sized product/refactor ideas (BRAIN-001..022 as of Pass 6, 2026-06-19) for brainstorm/planning intake; promote a BRAIN row to a sized backlog row when its first slice is ready
- `ai_docs/archive/plans/20260527T205134Z_backlog-sweep/plan.md` — Backlog sweep (20260527T205134Z), completed 2026-05-29, archived 2026-07-08 (30+ days stable). Shipped 6 initiatives across 6 PRs (#50, #51, #52, #57, #58, #59); closed 6 backlog rows.
- `ai_docs/archive/plans/20260620T020942Z_top-n-remediation/plan.md` — Top-N remediation (20260620T020942Z), completed 2026-06-20, archived 2026-08-30 (30+ days stable). Shipped 4 Medium rows across PRs #69-#72; `mypy-2x-migration` rerouted to `/backlog-sweep:prepare`.
- `ai_docs/archive/plans/20260620T215105Z_backlog-sweep/plan.md` — Backlog sweep (20260620T215105Z), completed 2026-06-20, archived 2026-08-30 (30+ days stable). 1 initiative, merged.
