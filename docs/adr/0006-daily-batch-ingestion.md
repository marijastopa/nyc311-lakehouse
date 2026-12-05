# 0006. Daily batch ingestion, no streaming

- Status: Superseded by [0012](0012-incremental-ingestion.md)
- Date: 2026-12-01

## Context

NYC Open Data publishes 311 data once a day. The SODA3 API requires an app token for every request. Records change after publication.

## Decision

Ingest in a daily batch.

- Initial load from the CSV export for 2020 to present; 2010–2019 is added later (Phase 8).
- Daily increments via the API, with a watermark on the `:updated_at` system field and a two-day overlap.
- The watermark approach is validated against the live API in Phase 1; if `:updated_at` cannot be used in a filter, the fallback becomes the default.
- Fallback: re-pull the last 60 days by created date and merge by `unique_key`.
- Raw API pages are stored in bronze as JSON Lines under `raw/311/ingest_date=YYYY-MM-DD/`.

## Consequences

**Positive**

- Simple, and easy to make idempotent: with deterministic paths and `MERGE INTO`, re-running a day gives the same result.
- Matches the source's publishing cadence.

**Negative**

- Data lags the source by about one to two days, because the portal itself publishes with a delay; the exact lag is measured in Phase 1.
- The initial CSV export is tens of gigabytes.

## Alternatives considered

- Kafka or another streaming platform: there is no real-time source to stream from, so it adds complexity without benefit.
- Loading full history through the paginated API: much slower than the CSV export.
