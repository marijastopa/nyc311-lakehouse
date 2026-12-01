# Data dictionary

Source data for the NYC 311 Lakehouse. This document is filled in during Phase 1. Field-level details are added after profiling (#8, #10).

## Datasets

All datasets are published by the City of New York on NYC Open Data (`data.cityofnewyork.us`). Figures were checked on 2026-12-01.

| Dataset ID | Name | Rows | `created_date` range | Last data update (UTC) | Use |
|---|---|---|---|---|---|
| `erm2-nwe9` | 311 Service Requests from 2020 to Present | 23,320,123 | 2020-01-01 to 2026-11-29 | 2026-12-01 03:05 | Primary source: initial load and daily increments |
| `76ig-c548` | 311 Service Requests from 2010 to 2019 | 22,613,917 | 2010-01-01 to 2019-12-31 | 2025-12-24 18:19 | Historical backfill (Phase 8) |
| `sqcr-6mww`, `sxmw-f24h`, `hy4q-igkk`, `aiww-p3af`, `uzcy-9puk`, `3rfa-3xsf` | 311 Service Requests for 2004 to 2009, one dataset per year | not checked | not checked | 2011 | Out of scope |

Together, the two datasets in scope hold 45,934,040 rows from 2010 to present.

- Row counts come from `SELECT count(*)` on the SODA3 query endpoint; the count for `erm2-nwe9` grows daily.
- `76ig-c548` is still updated occasionally (last in December 2025), so the history is not frozen. The Phase 8 backfill must handle later changes to it.

## API access (SODA3)

- Query endpoint: `POST https://data.cityofnewyork.us/api/v3/views/{id}/query.json`, with a JSON body containing a SoQL `query` and an optional `page` object (`pageNumber`, `pageSize`).
- Export endpoint: `https://data.cityofnewyork.us/api/v3/views/{id}/export.csv`, for full exports.
- Every request carries an app token in the `X-App-Token` header. The token is read from the `NYC_OPEN_DATA_APP_TOKEN` environment variable and is never stored in the repository.
- Throttling: Socrata documents that requests with an app token are currently not throttled unless abusive, and that throttled requests receive HTTP 429. The client still retries 429 and 5xx responses with exponential backoff.
- The maximum SODA3 page size is not documented. On 2026-12-01, page sizes of 10,000, 50,000 and 100,000 rows were all accepted (100,000 was the largest tested). The client defaults to 10,000 rows per page to keep responses small and retries cheap.
- Results have no implicit order. Paging must use an explicit `ORDER BY` to be stable.
- JSON responses return numeric values as strings (for example `"row_count": "23320123"`). Ingestion casts each field explicitly to its type instead of relying on JSON types.

## Publishing schedule and freshness

- `erm2-nwe9` is updated once a day. On 2026-12-01 the catalog reported the last data update at 03:05 UTC.
- In a sample query, records loaded on the same day had identical system timestamps (`:created_at`, `:updated_at`), which suggests they are set per publication batch. This is verified in #9.
- After the 2026-12-01 update, the newest `created_date` was 2026-11-29 02:06, so the data lags real time by roughly two days. The exact lag and how far back records change are measured in #9.

## Sample download (January 2026)

- Dataset `erm2-nwe9`, `created_date` from 2026-01-01 (inclusive) to 2026-02-01 (exclusive): 348,558 rows; written rows matched `count(*)` and every `unique_key` was unique.
- `SELECT *` on the SODA3 query endpoint returns the system fields (`:id`, `:version`, `:created_at`, `:updated_at`) and the `:@computed_region_*` fields.
- The download took about 11 minutes: 35 pages of up to 10,000 rows, plus one retry after a read timeout and the final `count(*)` query.
- As JSON Lines the sample is 616 MB (615,584,639 bytes), about 1.8 kB per row. Extrapolated to the 23.3 million rows from 2020 onward, that would be roughly 41 GB, which supports loading full history from the CSV export rather than through the API (ADR 0006).

## Timestamps

- `created_date` is returned without a time zone (for example `2026-11-29T02:06:01.000`). It is expected to be New York local time, and `closed_date` is expected to use the same format; both are confirmed during profiling (#8).
- The system fields `:created_at` and `:updated_at` are in UTC (ISO 8601 with a `Z` suffix).

## Fields

To be added after profiling (#8, #10).
