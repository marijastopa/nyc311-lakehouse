# NYC 311 Lakehouse

A lakehouse data platform that ingests New York City 311 service requests every day, stores them in Apache Iceberg tables (bronze, silver, gold), and serves a map-based web app with a 7-day demand forecast, a resolution time estimate and a heating vs. temperature analysis. The whole platform runs on Kubernetes and is deployed from code.

> **Status:** Phase 1 (data exploration) is in progress. See the [roadmap](#roadmap).

## Why this project

- **Real data at scale.** NYC 311 is one of the largest open civic datasets: tens of millions of service requests, published daily, and records keep changing after publication (status, resolution). That makes it a realistic case for incremental ingestion and upserts.
- **Platform engineering, not just analytics.** The goal is infrastructure as code, CI with security scanning, monitoring and alerting, runbooks, and a one-command setup.
- **Context.** Built as the course project for *Big Data in Infrastructure Systems* (master's studies, Faculty of Technical Sciences, University of Novi Sad) and as a portfolio project.

## Architecture (planned)

![Target architecture of the NYC 311 Lakehouse](docs/architecture/target-architecture.drawio.png)

Target architecture for Phases 2–7; most of it is not built yet. The PNG embeds its draw.io source and can be edited directly in [diagrams.net](https://app.diagrams.net). It is updated at the end of each phase.

Key design decisions are documented as [Architecture Decision Records](docs/adr/).

## Tech stack

| Layer | Technology |
|---|---|
| Local Kubernetes | k3d on Docker Desktop |
| Infrastructure as code | Terraform (helm and kubernetes providers), Helm values |
| Object storage | SeaweedFS (S3 API) |
| Table format and catalog | Apache Iceberg, Lakekeeper (Iceberg REST catalog) |
| Database | PostgreSQL via CloudNativePG |
| Processing | Apache Spark 4 (PySpark) |
| SQL engine | Trino |
| Orchestration | Apache Airflow 3 (KubernetesPodOperator) |
| Models | LightGBM, scikit-learn, statsmodels |
| API and web | FastAPI, React, Vite, deck.gl, MapLibre GL JS |
| Monitoring | kube-prometheus-stack |
| CI | GitHub Actions, GitHub Container Registry, Trivy, gitleaks |

## Repository layout (planned)

```
.
├── infra/            # k3d cluster config, Terraform
├── deploy/helm/      # Helm values per component
├── ingestion/        # NYC Open Data API client
├── jobs/             # Spark jobs (bronze → silver → gold)
├── quality/          # data quality checks
├── dags/             # Airflow DAGs
├── models/           # forecast and analytics models
├── services/api/     # FastAPI
├── web/              # React app
├── monitoring/       # dashboards and alert rules
├── notebooks/        # exploration
├── tests/
└── docs/             # ADRs, data dictionary, runbook
```

Directories are created when their first real file is added.

## Prerequisites

Developed and tested on macOS (Apple Silicon).

Phase 1 (local, without a cluster):

- uv (Python 3.12), direnv and make
- A free NYC Open Data app token

pre-commit comes with `uv sync` and installs its hooks, including gitleaks, on first use.

Full platform (later phases):

- At least 16 GB RAM (32 GB recommended)
- Docker Desktop, with at least 12 GB of memory allocated to it
- k3d, kubectl, Helm, Terraform
- Node.js (via fnm), Java 21 (for Spark)
- sops, age, Trivy

Exact tool versions will be pinned as components are added.

## Getting started

### Development setup

Phase 1 runs locally, without a cluster.

1. Install the Phase 1 prerequisites listed above.
2. Install the Python environment, including pre-commit from `uv.lock`, and the git hooks:

   ```bash
   uv sync
   uv run pre-commit install
   ```

3. Create `.envrc.local` (git-ignored) with your NYC Open Data app token, then run `direnv allow`:

   ```bash
   export NYC_OPEN_DATA_APP_TOKEN="your-app-token"
   ```

4. Run the tests:

   ```bash
   uv run pytest
   ```

5. Download the January 2026 sample:

   ```bash
   uv run python -m ingestion.download_sample
   ```

6. Profile the sample: `make profile` executes `notebooks/01_profile_sample.ipynb` into `data/profile/` (git-ignored) and leaves the committed notebook unchanged.

The full platform (`make up`) is not available yet.

## Security practices

In place:

- Repository rulesets without bypass actors (ADR 0011): every change to `main` needs a pull request, the CI checks and signed commits; the data-only `measurements` branch cannot be force-pushed or deleted; `v*` tags cannot be moved or deleted. The bot commits on `measurements` are unsigned.
- Secret scanning with gitleaks in pre-commit and in CI over the full git history, plus GitHub secret scanning with push protection.
- Workflow linting with actionlint (including shellcheck for `run:` scripts) and zizmor (offline) as pre-commit hooks, which CI runs on every pull request and push to `main`.
- GitHub Actions and pre-commit hooks pinned to commit SHAs, enforced by the repository setting that requires full-length SHA pins; the gitleaks binary that CI downloads is checksum-verified. The CI workflow has read-only repository access (`contents: read`); the measurement workflow has no permissions by default and grants each job only what it needs.
- A least-privilege scheduled workflow for the source measurements: the NYC Open Data token is a secret of the GitHub environment `nyc-open-data`, available only to runs from `main`; the job that holds it can only read the repository, and the job that writes to the `measurements` branch never sees it.
- Private vulnerability reporting, Dependabot alerts and security updates, and approval of workflow runs for pull requests from external contributors.
- No secrets in git: environment files, Terraform state and kubeconfig files are ignored.

All repository settings, with the reason for each, are listed in [docs/repository-settings.md](docs/repository-settings.md).

Planned with the platform (Phase 2 onward):

- Secrets in the repository only encrypted with SOPS and age.
- The local cluster reachable only from localhost: the Kubernetes API and all published ports bind to 127.0.0.1.
- No default passwords: credentials generated by Terraform and stored in Kubernetes Secrets.
- Pinned image and chart versions, image scanning with Trivy.
- Non-root containers with resource requests and limits, Pod Security Admission, least-privilege RBAC and default-deny NetworkPolicies.

## Roadmap

- [x] Phase 0: Repository setup
- [ ] Phase 1: Data exploration (local)
- [ ] Phase 2: Platform on Kubernetes
- [ ] Phase 3: Thin slice, end to end
- [ ] Phase 4: Full history (2020 onward) and incremental ingestion
- [ ] Phase 5: Analytics layer and web app (map with filters and a weekly time slider)
- [ ] Phase 6: Models and analytics modules (7-day forecast with an uncertainty interval and unusual-day flags, resolution time estimate, heating threshold vs. temperature, and the forecast, heating and service-performance views of the web app)
- [ ] Phase 7: Production readiness (CI, monitoring, alerting, runbook)
- [ ] Phase 8: Extensions (2010–2019 history, data quality module with a Grafana report)
- [ ] Phase 9: Final documentation and demo

## Source measurements

The SODA3 API is served by backend copies that are not always in sync, and `:updated_at` keeps only the last change of a record, so a day that is not measured cannot be reconstructed later. A scheduled GitHub Actions workflow therefore measures both 311 datasets every three hours, repeating each query and storing every answer with selected response headers on the data-only `measurements` branch. Methodology, observations and operations: [docs/source-measurements.md](docs/source-measurements.md).

## Data source

[NYC Open Data](https://opendata.cityofnewyork.us/), 311 Service Requests, published by the City of New York.

## License

Code is released under the [MIT License](LICENSE). Data is provided by NYC Open Data under its own terms of use.
