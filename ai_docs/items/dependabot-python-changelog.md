# dependabot-python-changelog — Supply release notes for automated Python updates

**row:** `dependabot-python-changelog` · **pri:** `Medium` · **size:** `M` · **verified:** `1ca71cba8dbdcf3310e9d42d045da4faeb723c40`

## Anchors

- `.github/dependabot.yml:6`
- `.github/workflows/ci.yml:36`
- `scripts/changelog_fragments.py:111`

## Acceptance

- [ ] An ordinary grouped Dependabot uv update supplies a valid maintenance fragment through a maintainer-controlled path and can complete required CI without a manual repair commit.
- [ ] Material PRs without a valid fragment still fail the changelog check.
- [ ] Any proposed workflow that writes to a PR branch has a reviewed trust boundary before implementation.

## Evidence

- Pre-existing · L0 · P1 · I5. The normal weekly Dependabot uv update changes `uv.lock` without a fragment. Required static CI stops before lint, type checks, and unit/contract validation until a maintainer supplies the fragment.
- PR #240 original head `2ce23fec5f5be2e785f35afe9e9ce985b1ecb1b5`, run `49695623938`: `Material changes require a changed, valid changelog fragment; found: uv.lock`. The repair adds the fragment for that individual update.

## Context

- The changelog check correctly enforces the release policy. The automated update path lacks a way to supply the required input.
