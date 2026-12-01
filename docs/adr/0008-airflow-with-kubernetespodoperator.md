# 0008. Orchestration with Airflow 3 and KubernetesPodOperator

- Status: Accepted
- Date: 2026-12-01

## Context

The daily pipeline has dependent steps and needs retries, backfills and visibility into runs.

## Decision

- Apache Airflow 3 from the official Helm chart (1.22), with LocalExecutor.
- Each task runs as a KubernetesPodOperator pod with its own image.
- No Celery or Redis.

## Consequences

**Positive**

- Each task is isolated, with its own dependencies.
- A widely used industry tool.
- Backfills and run history out of the box.

**Negative**

- Airflow itself needs an estimated 1.5–2 GB of memory.
- Pod start-up adds overhead to each task.

## Alternatives considered

- KubernetesExecutor: runs every task in a pod based on the Airflow image; with KubernetesPodOperator our job images stay independent of the Airflow image, and LocalExecutor is enough to launch and watch those pods.
- CeleryExecutor: needs Redis and worker pods.
- Plain Kubernetes CronJobs: kept as the fallback; no task dependencies, backfills or run UI.
