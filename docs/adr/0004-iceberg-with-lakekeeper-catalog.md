# 0004. Apache Iceberg tables with a Lakekeeper REST catalog

- Status: Accepted
- Date: 2026-12-01

## Context

311 records change after publication (status, resolution), so the silver layer needs upserts. We also want time travel and schema evolution. Plain Parquet files cannot do atomic upserts.

## Decision

Use Apache Iceberg 1.11 tables.

- `silver.service_requests` is updated with `MERGE INTO` on `unique_key`, with hidden partitioning by month of the created date.
- Lakekeeper is the Iceberg REST catalog, backed by PostgreSQL. Spark and Trino share it.

## Consequences

**Positive**

- ACID commits, upserts, time travel and schema evolution.
- Engine independence through the REST catalog standard.

**Negative**

- One more service to operate.
- Table maintenance (compaction, snapshot expiry, orphan file cleanup) is our responsibility, handled by a weekly maintenance DAG.
- Lakekeeper is a younger project than Hive Metastore, with a smaller user base.

## Alternatives considered

- Delta Lake: comparable features; Iceberg was chosen for its open REST catalog specification, which lets Spark and Trino share one catalog, and for hidden partitioning.
- JDBC catalog on the same PostgreSQL: the fallback if Lakekeeper does not work within two hours of effort.
- Hive Metastore: heavier, legacy.
- Plain Parquet: no upserts or transactions.
