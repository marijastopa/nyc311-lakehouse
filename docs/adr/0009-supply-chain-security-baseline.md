# 0009. Supply-chain security baseline

- Status: Accepted; partly superseded by [0010](0010-workflow-permissions.md) (workflow permissions)
- Date: 2026-12-01

## Context

Attacks increasingly target the software supply chain rather than servers. For example, the compromised `tj-actions/changed-files` GitHub Action printed CI secrets into the build logs of many repositories in 2025.

## Decision

- Commits are signed with SSH keys.
- gitleaks runs in pre-commit and in CI over the full git history.
- GitHub Actions and pre-commit hooks are pinned to commit SHAs, with the version in a comment.
- Tools downloaded in CI are pinned and checksum-verified.
- Workflows run with `contents: read` permissions and `persist-credentials: false`.
- Dependabot proposes updates for pinned actions.
- Secrets in the repository exist only encrypted with SOPS and age.
- Container images will be pinned and scanned with Trivy from Phase 7.

Note: the gitleaks pre-commit hook is pinned to v8.30.0 because `pre-commit autoupdate` tracks tags on the default branch, and v8.30.1 was released from a separate branch. CI uses the same version.

## Consequences

**Positive**

- A tag moved by an attacker cannot change what runs.
- Leaked credentials are usually caught before they are committed; CI catches anything that bypasses the local hook.

**Negative**

- SHA pins are less readable.
- Updates require review through pull requests.

## Alternatives considered

- Pinning by version tag only: a tag can be moved to a compromised commit.
- Secret scanning only in CI: a leaked credential would already be on the remote.
