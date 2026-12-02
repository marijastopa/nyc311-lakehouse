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
- Error responses are JSON objects with `code`, `error`, `message`, `status`, `data` and `source`; for example a SoQL type error returns HTTP 400 with code `soql.analyzer.typechecker.type-mismatch`. SoQL date functions such as `date_trunc_ymd` accept only floating timestamps, so they cannot be applied to the system fields `:created_at` and `:updated_at`.

## Publishing schedule and freshness

- `erm2-nwe9` is updated once a day. On 2026-12-01 the catalog reported the last data update at 03:05 UTC.
- In a sample query, records loaded on the same day had identical system timestamps (`:created_at`, `:updated_at`), which suggests they are set per publication batch. This is verified in #9.
- After the 2026-12-01 update, the newest `created_date` was 2026-11-29 02:06, so the data lags real time by roughly two days. The exact lag and how far back records change are measured in #9.
- Freshness, row counts and batches are measured automatically every three hours (#18); see [Source measurements](source-measurements.md). On 2026-12-02 the API was served by two backend copies, one of them a full daily batch behind for more than 10 hours, and the undocumented response header `x-soda2-data-out-of-date` named the dataset on every answer from the lagging copy.

## Sample download (January 2026)

- Dataset `erm2-nwe9`, `created_date` from 2026-01-01 (inclusive) to 2026-02-01 (exclusive): 348,558 rows; written rows matched `count(*)` and every `unique_key` was unique.
- `SELECT *` on the SODA3 query endpoint returns the system fields (`:id`, `:version`, `:created_at`, `:updated_at`) and the `:@computed_region_*` fields.
- The download took about 11 minutes: 35 pages of up to 10,000 rows, plus one retry after a read timeout and the final `count(*)` query.
- As JSON Lines the sample is 616 MB (615,584,639 bytes), about 1.8 kB per row. Extrapolated to the 23.3 million rows from 2020 onward, that would be roughly 41 GB, which supports loading full history from the CSV export rather than through the API (ADR 0006).

## Profile of the January 2026 sample (#8)

Measured with `notebooks/01_profile_sample.ipynb` on 2026-12-01 (348,558 rows).

### Structure

- The rows contain 52 distinct keys; `unique_key` is unique.
- Empty fields are left out of the JSON object instead of being sent as `null` or as empty strings; no empty strings occur. Ingestion treats a missing key as null.
- Every value is a JSON string except `location`, which is a GeoJSON object.
- Nine columns are missing in more than 94% of rows: `taxi_company_borough`, `road_ramp`, `bridge_highway_direction`, `due_date`, `bridge_highway_name`, `bridge_highway_segment`, `taxi_pick_up_location`, `vehicle_type` and `facility_type`.

### Types

- `unique_key`, `bbl`, `council_district`, the coordinates, the `:@computed_region_*` fields and all timestamp columns cast to numbers and timestamps without a single failure. Every `incident_zip` has five digits.
- `police_precinct` is text such as `Precinct 52`, not a number; the silver layer extracts the number.

### Categories

- `complaint_type` has 173 distinct values, 171 after trimming and upper-casing. Casing differs between agencies, for example `HEAT/HOT WATER` and `Illegal Parking`.
- The 30 most common complaint types cover 87.2% of requests, below the 90% target of #11.
- The largest types in January are `HEAT/HOT WATER` (22.9%), `Illegal Parking` (14.0%) and `Noise - Residential` (8.2%).
- Agencies: HPD 37.2%, NYPD 34.2%, DSNY 11.9%; all others below 5%.
- `borough` is `Unspecified` for 218 requests (0.06%). `status` has seven values, including `Unspecified` (3 requests).

### Open and closed requests

- 97.5% of requests have status `Closed`.
- `status` and `closed_date` disagree for 662 requests: 661 have a status other than `Closed` but a `closed_date` (513 of them `Assigned`), and one is `Closed` without a `closed_date`. The definition of an open request is decided before the silver layer is built.

### Timestamps and data quality

- 0.04% of `created_date` values are exactly midnight, so date-only values are rare.
- 43 requests (0.01%) have a `closed_date` before their `created_date`. The largest gap is almost exactly one year, which suggests a wrong year.
- No `closed_date` is later than the download date. The latest is 2026-11-27, so January requests were still being closed eleven months later.

### Location

- 1.27% of requests have no coordinates. No located request falls outside the bounding box latitude 40.49–40.92, longitude −74.27 to −73.68.
- `location` matches `latitude` and `longitude` in every row (maximum difference 5e-13 degrees) and is present in exactly the same rows. The silver layer keeps `latitude` and `longitude` and drops `location`.

### System fields (input for #9)

- `:created_at` has only 51 distinct values, from 2026-01-02 to 2026-11-21, with both extremes around 02:31–02:33 UTC. This indicates daily publication batches, and at least one January request was first published in November.
- `:updated_at` has 341 distinct values up to 2026-12-01, and every row has an `:updated_at` later than its `:created_at`.
- A re-pull of the last 60 days by `created_date`, the fallback in ADR 0006, would therefore miss late-arriving and late-updated records. #9 measures whether a watermark on `:updated_at` captures them.

## Timestamps

- `created_date` and `closed_date` use the format `YYYY-MM-DDThh:mm:ss.sss` without a time zone in every row of the January 2026 sample. They are New York local time: requests per hour are lowest at 03:00–04:00 and highest at 09:00–12:00, which matches the city's daily rhythm (#8).
- The system fields `:created_at` and `:updated_at` are in UTC (ISO 8601 with a `Z` suffix).

## Fields

To be added after profiling (#8, #10).
