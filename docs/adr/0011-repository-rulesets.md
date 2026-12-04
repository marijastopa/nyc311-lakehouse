# 0011. Repository rulesets

- Status: Accepted
- Date: 2026-12-03

## Context

The repository became public on 2026-12-03. Until then, the pull request workflow, required CI checks and signed commits (ADR 0009) were conventions that nothing enforced. Since ADR 0010, one workflow job (`publish` in `measure-source.yml`) holds `contents: write`, so the repository must also protect `main` from that token. The data-only `measurements` branch must not be rewritten or deleted, and version tags (`v*`, set at the end of a phase; the first is `v0.0.1` for Phase 0) must keep pointing to the same commit. The owner works alone, so nobody else can approve a pull request.

## Decision

Three repository rulesets, all active and without bypass actors:

- `main` (the default branch): restrict deletions, block force pushes, require signed commits, require a pull request with 0 approvals and resolved conversations, and require the CI checks "Lint and file checks", "Tests" and "Secret scan (full history)" (not strict).
- `measurements`: restrict deletions and block force pushes.
- `release tags` (`refs/tags/v*`): restrict deletions and restrict updates, so tags are immutable.

The required status checks are not strict: a pull request does not have to be up to date with `main` before merging. In a solo project there is rarely more than one open pull request, and strict checks would force an extra update and CI run before every merge. The accepted risk is that two changes that pass CI separately break `main` together; CI runs again on every push to `main`, so such a break shows up right after the merge.

The rulesets are kept as JSON in `.github/rulesets/`, exactly as applied. The owner applies them with `gh api` (`POST` for a new ruleset, `PUT` with its ID for a change) and checks for drift manually with `gh api` and `jq`, as described in `docs/repository-settings.md`. A change is made in a pull request first and applied after the merge.

## Consequences

**Positive**

- The conventions of ADR 0009 are enforced: every change to `main` needs a pull request with green CI and signed commits.
- With no bypass actors, the rules also apply to workflows, so the write token of the `publish` job cannot reach `main` and cannot rewrite `measurements`.
- Published measurements and version tags cannot be rewritten or removed.
- The rules are reviewable in git and can be re-applied from the files.

**Negative**

- The live rules can drift from the files, because applying them is a manual step; the drift check is manual too.
- The owner cannot bypass the rules either: every fix to `main` needs a pull request and green CI. If CI is broken by an outside cause, the ruleset must be changed through the API to merge.
- With 0 approvals, nobody reviews the owner's own pull requests; review consists of CI and resolved conversations.
- Renaming a CI job blocks merges into `main` until the `main` ruleset is updated.

## Alternatives considered

- Classic branch protection rules. Rulesets were chosen for differences stated in GitHub's "About rulesets": "Multiple rulesets can apply to the same branch at the same time, while only one branch protection rule applies"; "Anyone with read access to a repository can view its active rulesets", which makes the protection visible in a public repository; and "You can change a ruleset's enforcement status without deleting the ruleset." Rulesets also cover tags with the same mechanism, which the `release tags` ruleset uses.
- Requiring one approval: impossible in a solo project, because GitHub does not let authors approve their own pull requests.
- The owner as a bypass actor: convenient, but the rules would become advisory exactly when they matter.
- Managing the rulesets with Terraform (GitHub provider) or Safe Settings: deliberately deferred, because both need a token with admin rights stored somewhere, which is a larger risk than manual application for one repository.
- No protection: the write token of the `publish` job could push to `main`.
