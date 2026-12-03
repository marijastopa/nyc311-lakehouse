# 0010. Workflow permissions

- Status: Accepted
- Date: 2026-12-02

## Context

ADR 0009 states that workflows run with `contents: read` permissions and `persist-credentials: false`. The source measurement workflow (#18) must publish its results by pushing to the data-only `measurements` branch, which needs `contents: write` and a stored Git credential in one job. The same workflow also holds the NYC Open Data app token. A job that holds a secret, runs repository code and can write to the repository would let a single compromised dependency or script both read the token and change the repository.

## Decision

This ADR replaces the permissions bullet of ADR 0009; the rest of ADR 0009 stays in force.

- Every workflow sets `permissions` at the top level. New workflows start with `permissions: {}` and grant permissions per job, with a comment on each grant that says why it is needed.
- The CI workflow stays read-only: `contents: read` at the top level.
- Exactly one job may hold `contents: write`: `publish` in `measure-source.yml`. It is allowed under these conditions:
  - it holds no secret other than the automatic `GITHUB_TOKEN`; the API token stays in the read-only `measure` job;
  - it runs no repository code: it checks out only the `measurements` branch and runs pinned actions and the inline script of the workflow file;
  - it downloads the artifact before the checkout that stores the push credential, so no third-party action runs while that credential is on disk;
  - it treats the artifact as data: only paths that match the expected layout are accepted, each file is added by name, and the job never changes a published file.
- `persist-credentials: false` is set on every checkout except the one in `publish`, which needs the credential to push. zizmor's `artipacked` finding is ignored there inline, with the reason.
- Any further write permission needs a new ADR.

## Consequences

**Positive**

- Measurements are published automatically without giving write access to the job that holds the API token or runs project code.
- Every permission is visible and explained next to where it is granted, which zizmor's pedantic persona checks.

**Negative**

- A credential that can write repository contents is on disk for the rest of the `publish` job.
- The API token is still a repository secret, readable by any workflow run in the repository, until it moves to an environment limited to `main` (#29).

## Alternatives considered

- One job that measures and pushes: the token, the project code and write access would share one job.
- Pushing with a personal access token or a deploy key: one more long-lived secret to manage.
- Keeping the results only as workflow artifacts: artifacts expire, and the measurements must be kept for months.
- External storage such as an object store: more credentials and costs for a small amount of data.

## Update 2026-12-03

The repository is public since 2026-12-03 (#29). The API token is now a secret of the environment `nyc-open-data`, whose deployment branches are limited to `main`; the `measure` job references that environment, and the repository secret is deleted after the first verified run. The negative consequence above about the repository secret therefore no longer applies. Repository rulesets without bypass actors ([ADR 0011](0011-repository-rulesets.md)) additionally keep the `contents: write` token of the `publish` job away from `main`. The decision of this ADR is unchanged.
