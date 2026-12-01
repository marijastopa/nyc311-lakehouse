# 0005. PostgreSQL with CloudNativePG, no Bitnami artifacts

- Status: Accepted
- Date: 2026-12-01

## Context

Airflow and Lakekeeper need PostgreSQL. Since 28 August 2025 Bitnami no longer publishes free Helm charts and images; older images were moved to the unsupported `bitnamilegacy` repository. The official Airflow Helm chart still includes Bitnami PostgreSQL as a dependency.

## Decision

- The CloudNativePG operator (1.30) runs one PostgreSQL cluster with the databases `airflow` and `lakekeeper`.
- The PostgreSQL bundled in the Airflow chart is disabled.
- No Bitnami charts or images are used anywhere in the project.

## Consequences

**Positive**

- A widely adopted PostgreSQL operator for Kubernetes.
- Declarative configuration.
- Built-in backups to S3 (used in Phase 7).

**Negative**

- One more operator to learn.
- A single instance locally, without high availability.

## Alternatives considered

- Bitnami PostgreSQL: no longer maintained for free.
- A single plain postgres pod: kept as the fallback.
