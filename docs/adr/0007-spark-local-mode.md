# 0007. Spark 4 (PySpark) in local mode first

- Status: Accepted
- Date: 2026-12-01

## Context

The dataset has tens of millions of rows (exact counts are recorded in the data dictionary), and full reprocessing must be possible. Daily increments, however, are small, and the cluster has one node.

## Decision

Run PySpark 4 in local mode inside a single pod. The Spark Operator is deferred to Level 3.

## Consequences

**Positive**

- Simple deployment.
- The same job code can later run on a real Spark cluster.

**Negative**

- Parallelism is limited to one pod's CPU cores.
- Estimated memory peaks of about 4–6 GB during jobs, to be measured in Phase 2.
- Spark start-up time is large compared to the small daily increments.

## Alternatives considered

- Spark Operator now: adds complexity before it is needed.
- Only DuckDB or PyIceberg: good for small increments and kept as a fallback for them, but weaker for full reprocessing.
