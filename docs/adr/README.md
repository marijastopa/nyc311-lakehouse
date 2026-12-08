# Architecture Decision Records

An Architecture Decision Record (ADR) is a short document that captures one significant design decision: its context, the decision itself, its consequences and the alternatives considered. To add one, copy [template.md](template.md) to `NNNN-short-title.md` using the next free number, start with status Proposed, and change it to Accepted once the decision is made. Accepted ADRs only receive editorial fixes; if the decision changes, a new ADR supersedes it and the old one's status becomes Superseded by NNNN. When a consequence or circumstance of an accepted ADR changes but the decision stays the same, a dated "Update YYYY-MM-DD" section may be added at the end; the original text is not rewritten (example: ADR 0010). This is a factual correction that does not change the decision, as ADR 0001 allows.

| Number | Title | Status |
|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-local-kubernetes-with-k3d.md) | Local Kubernetes with k3d on Docker Desktop | Accepted |
| [0003](0003-seaweedfs-object-storage.md) | SeaweedFS as S3-compatible object storage | Accepted |
| [0004](0004-iceberg-with-lakekeeper-catalog.md) | Apache Iceberg tables with a Lakekeeper REST catalog | Accepted |
| [0005](0005-postgresql-with-cloudnativepg.md) | PostgreSQL with CloudNativePG, no Bitnami artifacts | Accepted |
| [0006](0006-daily-batch-ingestion.md) | Daily batch ingestion, no streaming | Superseded by 0012 |
| [0007](0007-spark-local-mode.md) | Spark 4 (PySpark) in local mode first | Accepted |
| [0008](0008-airflow-with-kubernetespodoperator.md) | Orchestration with Airflow 3 and KubernetesPodOperator | Accepted |
| [0009](0009-supply-chain-security-baseline.md) | Supply-chain security baseline | Accepted, partly superseded by 0010 |
| [0010](0010-workflow-permissions.md) | Workflow permissions | Accepted |
| [0011](0011-repository-rulesets.md) | Repository rulesets | Accepted |
| [0012](0012-incremental-ingestion.md) | Incremental ingestion by a watermark on :updated_at | Accepted |
