# 0003. SeaweedFS as S3-compatible object storage

- Status: Accepted
- Date: 2026-12-01

## Context

Iceberg needs S3-compatible object storage. MinIO stopped publishing Docker images for its free Community Edition in October 2025 and archived the repository on 13 February 2026, so it no longer receives security fixes.

## Decision

Use SeaweedFS, only as S3 storage.

- Buckets: `raw` (bronze) and `lakehouse` (Iceberg tables).
- Spark uses Iceberg `S3FileIO`, not Hadoop S3A.
- Path-style access.
- Static access keys from a Kubernetes Secret, since there is no STS service locally.

## Consequences

**Positive**

- Actively developed.
- Documented integration with Spark and Trino.

**Negative**

- Smaller community than MinIO.
- With Hadoop S3A it requires disabling change detection, which is why `S3FileIO` is used.

## Alternatives considered

- MinIO: no longer maintained as free software.
- Apache Ozone: used in the official Apache Polaris guide for a local lakehouse on k3d, but heavier; kept as the fallback.
