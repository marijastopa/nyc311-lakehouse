# Security Policy

## Supported versions

Only the latest state of the `main` branch is supported.

## Reporting a vulnerability

Please do not report security issues in public issues or pull requests. Use GitHub's private vulnerability reporting instead: open the **Security** tab of this repository and choose **Report a vulnerability**.

Please include a description of the issue, steps to reproduce it, and its potential impact. You can expect an initial response within 7 days.

## Security practices

The security baseline of this project is described in [ADR 0009](docs/adr/0009-supply-chain-security-baseline.md). In short: signed commits, secret scanning with gitleaks in pre-commit and CI, GitHub Actions and pre-commit hooks pinned to commit SHAs, least-privilege CI permissions, and no plaintext secrets in the repository. Dependabot alerts, GitHub secret scanning with push protection and rulesets that protect `main` are enabled; see [docs/repository-settings.md](docs/repository-settings.md).
