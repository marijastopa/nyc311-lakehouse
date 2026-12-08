# Data dictionary

Source data for the NYC 311 Lakehouse. This document is filled in during Phase 1.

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
- Throttling: Socrata documents that requests with an app token are currently not throttled unless abusive, and that throttled requests receive HTTP 429. The client still retries HTTP 429, 500, 502, 503 and 504 (`RETRY_STATUS_CODES` in `ingestion/soda.py`) and network errors with exponential backoff.
- The maximum SODA3 page size is not documented. On 2026-12-01, page sizes of 10,000, 50,000 and 100,000 rows were all accepted (100,000 was the largest tested). The client defaults to 10,000 rows per page to keep responses small and retries cheap.
- Results have no implicit order. Paging must use an explicit `ORDER BY` to be stable.
- JSON responses return numeric values as strings (for example `"row_count": "23320123"`). Ingestion casts each field explicitly to its type instead of relying on JSON types.
- Error responses are JSON objects with `code`, `error`, `message`, `status`, `data` and `source`; for example a SoQL type error returns HTTP 400 with code `soql.analyzer.typechecker.type-mismatch`. SoQL date functions such as `date_trunc_ymd` accept only floating timestamps, so they cannot be applied to the system fields `:created_at` and `:updated_at`.
- Transient errors: valid queries can fail with HTTP 400 and the code `soql.query-coordinator.no-secondaries-for-all-datasets` or `soql.query-coordinator.no-secondaries-for-dataset`; the same queries are answered at other times. [ADR 0012](adr/0012-incremental-ingestion.md#decision), decision b, treats them like a stale answer, not as a request error. The client retries HTTP 429, 500, 502, 503 and 504 (`RETRY_STATUS_CODES` in `ingestion/soda.py`) but not these 400 codes; `ingestion/measure_updates.py` repeats such a query with a new alias, like a stale answer ([#54](https://github.com/marijastopa/nyc311-lakehouse/issues/54)).

## Publishing schedule and freshness

- `erm2-nwe9` is updated once a day. On 2026-12-01 the catalog reported the last data update at 03:05 UTC.
- In a sample query, records loaded on the same day had identical system timestamps (`:created_at`, `:updated_at`), which suggested that they are set per publication batch. #9 confirmed this; see [System fields and the daily publication](#system-fields-and-the-daily-publication-9).
- After the 2026-12-01 update, the newest `created_date` was 2026-11-29 02:06, so the data lags real time by roughly two days. The measured lag is in [Publication lag](#publication-lag-observation); how far back records change is in the context of [ADR 0012](adr/0012-incremental-ingestion.md).
- Freshness, row counts and batches are measured by a workflow scheduled every three hours (#18); see [Source measurements](source-measurements.md), where [scheduled runs can be late or missing](source-measurements.md#methodology-and-limitations). On 2026-12-02 the API was served by two backend copies, one of them a full daily batch behind for more than 10 hours, and the undocumented response header `x-soda2-data-out-of-date` named the dataset on every answer from the lagging copy. Later observations of the backend copies are in [ADR 0012](adr/0012-incremental-ingestion.md).

## Sample download (January 2026)

- Dataset `erm2-nwe9`, `created_date` from 2026-01-01 (inclusive) to 2026-02-01 (exclusive): 348,558 rows; written rows matched `count(*)` and every `unique_key` was unique.
- `SELECT *` on the SODA3 query endpoint returns the system fields (`:id`, `:version`, `:created_at`, `:updated_at`) and the `:@computed_region_*` fields.
- The download took about 11 minutes: 35 pages of up to 10,000 rows, plus one retry after a read timeout and the final `count(*)` query.
- As JSON Lines the sample is 616 MB (615,584,639 bytes), about 1.8 kB per row. Extrapolated to the 23.3 million rows from 2020 onward, that would be roughly 41 GB, which supports loading full history from the CSV export rather than through the API ([ADR 0012](adr/0012-incremental-ingestion.md), which keeps the CSV initial load of ADR 0006).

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

- `complaint_type` has 173 distinct values, 171 after normalisation with `normalise_complaint_type` in `jobs/categories.py` (casefold, strip, collapse whitespace) (C1). Casing differs between agencies, for example `HEAT/HOT WATER` and `Illegal Parking`, and within a type: in January `plumbing` occurs as `PLUMBING` (8,695) and `Plumbing` (259), and `elevator` as `Elevator` (2,003) and `ELEVATOR` (146) (C1); in July also `general`, as `GENERAL` (4,501) and `General` (1) (C2).
- The 30 most common normalised types cover 87.27% of requests (C1).
- The category mapping of #11 is `jobs/complaint_categories.toml`: 11 categories plus `other`, and 55 complaint types. It covers 93.50% of requests in January (C1) and 91.38% in July 2026 (C2).
- The largest types in January are `HEAT/HOT WATER` (22.9%), `Illegal Parking` (14.0%) and `Noise - Residential` (8.2%).
- Agencies: HPD 37.2%, NYPD 34.2%, DSNY 11.9%; all others below 5%.
- `borough` is `Unspecified` for 218 requests (0.06%). `status` has seven values, including `Unspecified` (3 requests).

C1 and C2 are runs of the committed category CLI on 2026-12-08 (local files, no API):

- C1: `uv run python -m jobs.categories data/sample/erm2-nwe9_2026-01-01_2026-02-01.jsonl` (348,558 rows, sha256 `3f10340b6c8251a01e4833c8e5985c5a370f4001b840c203613cf5a71eb9f38f`)
- C2: `uv run python -m jobs.categories data/sample/erm2-nwe9_2026-07-01_2026-08-01.jsonl` (343,196 rows, sha256 `aa0a2ce9f45e5f7da734dba210316d3ef443d05cf365a542bd01b016f06915a0`)

### Complaint type changes

- **DEP water and sewer types.** In the July 2026 sample, `water system` and `sewer` have no requests in the last days of the month while `water maintenance` and `sewer maintenance` continue (ad hoc inspection of the July 2026 sample, cause not confirmed). Whether the old types stopped for good is not visible in this sample. All four types map to `water_sewer` in `jobs/complaint_categories.toml`, so the category series stays continuous. A data check in Phase 4 will flag a type that stops abruptly while another one starts.
- **HPD letter case.** An ad hoc inspection found that a re-publication of HPD requests changed `complaint_type` only in letter case, for example `HEAT/HOT WATER` to `Heat/Hot Water`; see [Re-publication with a changed created_date](#re-publication-with-a-changed-created_date). `normalise_complaint_type` maps such spellings to one type.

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
- A re-pull of the last 60 days by `created_date`, the fallback in ADR 0006, would therefore miss late-arriving and late-updated records. [ADR 0012](adr/0012-incremental-ingestion.md) answers the question of #9: it adopts a watermark on `:updated_at` and rejects the 60-day fallback.

## System fields and the daily publication (#9)

Measured from 2026-12-02 to 2026-12-06; the three attempts for 2026-12-07 got no answer from a current backend copy (S12 to S14). The tags S1 to S14 name the tool, run, revision and command behind each number; they are listed under "Sources" in [ADR 0012](adr/0012-incremental-ingestion.md). How the measurements are run, and their limitations, is in [Source measurements](source-measurements.md#update-batches-and-changed-rows-9).

### System fields

| Field | What the measurements show |
|---|---|
| `:id` | Not measured. `compare_snapshots` treats it as a system field and does not compare it. |
| `:version` | Not measured by a committed tool. `compare_snapshots` treats it as a system field and does not compare it. |
| `:created_at` | When the row was first published (UTC). On 2026-12-04, the 12,265 rows with `:created_at` on that day were all in the batches after the large one; the large batch contained none (S2). The same held for the 11,477 new rows of 2026-12-05 (S8) and the 11,364 of 2026-12-06 (S10). |
| `:updated_at` | The time of the last touch only. The batch of 2026-12-03 02:33:02.204Z had 531,946 rows on 2026-12-03 and 11,099 on 2026-12-04, after the next publication had touched most of its rows again (S1). Filters such as `:updated_at >= '2026-12-04T00:00:00.000Z'` (a fixed timestamp with milliseconds and Z) work (S2). |

### Daily publication pattern

One large batch (one exact `:updated_at` value) at about 02:33 UTC touches existing rows of all ages; the new rows follow in a few smaller batches 6 to 30 minutes later (S1, S8, S10).

| Publication day | Large batch | Rows in it | New-row batches (UTC) | Rows touched that day | `count(*)` after |
|---|---|---|---|---|---|
| 2026-12-02 | 02:32:44.527Z | 531,552 | 02:45:41 to 02:45:44 | 543,908 | 23,341,617 |
| 2026-12-03 | 02:33:02.204Z | 531,946 | 02:39:24 to 02:39:26 | 544,606 | 23,354,243 |
| 2026-12-04 | 02:33:04.398Z | 535,670 | 02:46:22 to 02:46:25 | 547,982 | 23,366,508 |
| 2026-12-05 | 02:32:50.039Z | 539,518 | 02:58:40 to 02:58:46 | 551,045 | 23,377,985 |
| 2026-12-06 | 02:33:03.869Z | 543,313 | 03:03:11 to 03:03:22 | 554,718 | 23,389,349 |
| 2026-12-07 | no result: no current copy (S12 to S14) | | | | |

The values for 2026-12-02 to 2026-12-04 are from S1: the first scheduled `measure_source` run after each publication (2026-12-02 19:50, 2026-12-03 11:45 and 2026-12-04 08:00 UTC), using only batch samples from a current backend copy. On 2026-12-05 and 2026-12-06, the first scheduled runs after the publication (12:08 and 12:05 UTC) got no answer from a current copy, so those rows come from the evening runs (S11: 2026-12-05 20:37 and 2026-12-06 20:39 UTC) and, for the new-row batches, from `measure_updates` (S8, S10). The batch lists of S8 and S10 are identical to those of the current-copy batch samples of S11.

The rows touched on each day, by age (publication day minus the date of `created_date`):

| Day | 0d | 1d | 2d | 3-7d | 8-30d | 31-60d | 61-365d | >365d | Source |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-04 | 0 | 567 | 11,971 | 54,084 | 50,387 | 9,413 | 182,721 | 238,839 | S2 |
| 2026-12-05 | 0 | 479 | 11,365 | 55,630 | 51,644 | 9,861 | 179,514 | 242,552 | S8 |
| 2026-12-06 | 0 | 610 | 11,110 | 57,926 | 52,155 | 10,344 | 175,137 | 247,436 | S10 |

On all three days, the oldest touched row had `created_date` 2020-01-01T11:48:00.000 (S2, S8, S10).

### Publication lag (observation)

On 2026-12-04, the 12,265 new rows were 1 day old (567), 2 days old (11,460), 3 to 7 days old (223) or 8 to 30 days old (15), by `created_date` (S2). So 98.1% were 1 or 2 days old, and the oldest new row had `created_date` 2026-11-23T00:24:59.000 (S2).

On 2026-12-05, the 11,477 new rows were 1 day old (479), 2 days old (10,798), 3 to 7 days old (190) or 8 to 30 days old (10) (S8): 98.3% were 1 or 2 days old, and the oldest had `created_date` 2026-11-23T03:00:13.000 (S8).

On 2026-12-06, the 11,364 new rows were 1 day old (610), 2 days old (10,631), 3 to 7 days old (115), 8 to 30 days old (6) or 61 to 365 days old (2) (S10): 98.9% were 1 or 2 days old, and the oldest had `created_date` 2026-09-15T06:36:42.000, 82 days before the publication day (S10). Such a late arrival is outside the window of the 60-day fallback; see the context of [ADR 0012](adr/0012-incremental-ingestion.md).

These are three days; 2026-12-07 has no result (S12 to S14). Whether the lag of about two days holds is open.

### Re-publication with a changed created_date

In the publication of 2026-12-03, `created_date` changed in 4,087 of the compared rows, `complaint_type` in 4,087, `landmark` in 4,087 and `descriptor` in 4,088 (S4; `compare_snapshots` counts each field separately). An ad hoc inspection on 2026-12-04, made without a committed tool and therefore given here without numbers, found that these fields changed together, that the rows were HPD requests, that `complaint_type` changed only in letter case (for example `HEAT/HOT WATER` to `Heat/Hot Water`), and that `created_date` mostly changed only in the time of day, with a few rows moving to another date. Because `created_date` can change, a row can move between `created_date` partitions; ADR 0012 therefore merges by `unique_key` across the whole table. Whether such re-publications repeat is unknown, and the date changes are not yet measured with a committed tool.

## Timestamps

- `created_date` and `closed_date` use the format `YYYY-MM-DDThh:mm:ss.sss` without a time zone in every row of the January 2026 sample. They are New York local time: requests per hour are lowest at 03:00–04:00 and highest at 09:00–12:00, which matches the city's daily rhythm (#8).
- The system fields `:created_at` and `:updated_at` are in UTC (ISO 8601 with a `Z` suffix).

## Fields

One row per key of the January 2026 sample (#10), grouped by purpose. The columns:

- **Socrata type (F1):** `dataTypeName` in the dataset metadata. `calendar_date` is a date and time without a time zone ([Timestamps](#timestamps)).
- **Cast target (N1):** the type the profiling notebook casts the value to, and how many non-empty values failed. These are tested assumptions; the silver schema is decided when the silver layer is built. "—" means that no cast was tested and the value stays text.
- **Present (N1):** the share of rows that contain the key; 100% only when the key is in all 348,558 rows. A missing key means null; empty strings do not occur ([Structure](#structure)).
- **Meaning:** a short summary of the F1 description.
- **Data quality notes:** links to the profile above; new numbers come only from N1.

F1 and N1 are the inputs of this section (local files):

- F1: the metadata of `erm2-nwe9`, fetched manually on 2026-12-08 with `curl -sS --fail -o data/metadata/erm2-nwe9_views_2026-12-08.json https://data.cityofnewyork.us/api/views/erm2-nwe9.json` (sha256 `778f91ed0ba1eaad9cb4836f762849505e493a11f69c18ea77b9c7289ca9ffa0`). It describes every column except the four system fields. It is not written by code in this repository and supplies types and descriptions only, no numbers.
- N1: `notebooks/01_profile_sample.ipynb` (last changed in `2da3ce4`), executed with `make profile` on `main` at `edd931e` on 2026-12-08, on the January sample (348,558 rows, sha256 `3f10340b6c8251a01e4833c8e5985c5a370f4001b840c203613cf5a71eb9f38f`), sections 1 to 3. The outputs are not committed.

### Identifier fields

| Field | Socrata type (F1) | Cast target (N1) | Present (N1) | Meaning | Data quality notes |
|---|---|---|---|---|---|
| `unique_key` | text | BIGINT, 0 failed | 100% | Identifier of the service request in the open dataset; the merge key for silver ([ADR 0012](adr/0012-incremental-ingestion.md), decision c). | Unique in the sample ([Structure](#structure)). |

### Timestamp fields

| Field | Socrata type (F1) | Cast target (N1) | Present (N1) | Meaning | Data quality notes |
|---|---|---|---|---|---|
| `created_date` | calendar_date | TIMESTAMP, 0 failed | 100% | When the request was created. | Floating timestamp in New York local time ([Timestamps](#timestamps)); can change in a re-publication ([Re-publication](#re-publication-with-a-changed-created_date)). |
| `closed_date` | calendar_date | TIMESTAMP, 0 failed | 97.73% | When the responding agency closed the request. | Disagrees with `status` in some rows ([Open and closed requests](#open-and-closed-requests)); some precede `created_date` ([Timestamps and data quality](#timestamps-and-data-quality)). |

### Classification fields

| Field | Socrata type (F1) | Cast target (N1) | Present (N1) | Meaning | Data quality notes |
|---|---|---|---|---|---|
| `agency` | text | — | 100% | Acronym of the responding city agency. | Shares in [Categories](#categories). |
| `agency_name` | text | — | 100% | Full name of the responding agency. |  |
| `complaint_type` | text | — | 100% | Top-level topic of the request, defined by the agencies; the portal now calls it Problem. New values can appear. | Spelling variants, normalisation and the category mapping in [Categories](#categories); renamed and re-cased types in [Complaint type changes](#complaint-type-changes). |
| `descriptor` | text | — | 99.99% | Second level: more detail on the complaint type (Problem Detail); not always required. | Changed in a re-publication ([Re-publication](#re-publication-with-a-changed-created_date)). |
| `descriptor_2` | text | — | 60.40% | Optional third level of detail, used only for some complaint types. |  |
| `status` | text | — | 100% | Status of the request. | Includes `Unspecified` ([Categories](#categories)); see [Open and closed requests](#open-and-closed-requests). |
| `open_data_channel_type` | text | — | 100% | How the request reached 311, for example by phone, online or mobile. |  |

### Location fields

| Field | Socrata type (F1) | Cast target (N1) | Present (N1) | Meaning | Data quality notes |
|---|---|---|---|---|---|
| `incident_address` | text | — | 97.23% | House number of the incident address, as given by the submitter. |  |
| `street_name` | text | — | 97.22% | Street name of the incident address, as given by the submitter. |  |
| `cross_street_1` | text | — | 57.17% | First cross street of the geo-validated location. |  |
| `cross_street_2` | text | — | 57.16% | Second cross street of the geo-validated location. |  |
| `intersection_street_1` | text | — | 54.47% | First intersecting street of the geo-validated location. |  |
| `intersection_street_2` | text | — | 54.48% | Second intersecting street of the geo-validated location. |  |
| `address_type` | text | — | 99.60% | Which kind of location information is available. |  |
| `location_type` | text | — | 90.29% | Type of place the address refers to. |  |
| `landmark` | text | — | 48.39% | Name of the landmark, if the location is one. | Changed in a re-publication ([Re-publication](#re-publication-with-a-changed-created_date)). |
| `city` | text | — | 96.01% | City of the incident location, from geo-validation. |  |
| `incident_zip` | text | text, five digits checked | 99.28% | ZIP code of the incident location, from geo-validation. | Every present value has five digits ([Types](#types)). |
| `borough` | text | — | 100% | Borough, given by the submitter and confirmed by geo-validation. | Includes `Unspecified` ([Categories](#categories)). |
| `community_board` | text | — | 100% | Community board, from geo-validation. |  |
| `council_district` | text | INTEGER, 0 failed | 98.33% | City Council district of the request. |  |
| `police_precinct` | text | INTEGER (all failed) | 100% | NYPD precinct of the request. | Text such as `Precinct 52`; the silver layer extracts the number ([Types](#types)). |
| `bbl` | text | BIGINT, 0 failed | 90.95% | Borough, block and lot: the tax parcel of the location, from geo-validation. |  |
| `x_coordinate_state_plane` | number | DOUBLE, 0 failed | 98.73% | Geo-validated X coordinate of the incident location. | Present in 1 more row than `latitude` (N1). |
| `y_coordinate_state_plane` | number | DOUBLE, 0 failed | 98.74% | Geo-validated Y coordinate of the incident location. | Present in 25 more rows than `latitude` (N1). |
| `latitude` | number | DOUBLE, 0 failed | 98.73% | Latitude of the incident location. | Missing rows and bounding box in [Location](#location). |
| `longitude` | number | DOUBLE, 0 failed | 98.73% | Longitude of the incident location. | See [Location](#location). |
| `location` | point | — | 98.73% | The same point as `latitude` and `longitude`, as one value. | A GeoJSON object, the only non-string value; the silver layer drops it ([Location](#location)). |
| `park_facility_name` | text | — | 100% | Name of the Parks Department facility, if the location is one. | Present in every row, although F1 describes it only for Parks Department facilities; its values are not profiled here. |
| `park_borough` | text | — | 100% | Borough of the incident if the location is a Parks Department facility. | Present in every row, although F1 describes it only for Parks Department facilities; its values are not profiled here. |

### Resolution fields

| Field | Socrata type (F1) | Cast target (N1) | Present (N1) | Meaning | Data quality notes |
|---|---|---|---|---|---|
| `resolution_description` | text | — | 98.95% | The last action the agency took on the request; may describe next steps. |  |
| `resolution_action_updated_date` | calendar_date | TIMESTAMP, 0 failed | 99.16% | When the agency last updated the request. |  |

### Sparse fields (more than 94% missing)

| Field | Socrata type (F1) | Cast target (N1) | Present (N1) | Meaning | Data quality notes |
|---|---|---|---|---|---|
| `taxi_company_borough` | text | — | 0.06% | Borough of the taxi company, for taxi complaints. |  |
| `road_ramp` | text | — | 0.24% | Whether the bridge or highway issue was on the road or on a ramp. |  |
| `bridge_highway_direction` | text | — | 0.26% | Direction on the bridge or highway where the issue took place. |  |
| `due_date` | calendar_date | TIMESTAMP, 0 failed | 0.32% | When the agency is expected to update the request, based on its internal service levels. |  |
| `bridge_highway_name` | text | — | 0.48% | Name of the bridge or highway, for bridge and highway complaints. |  |
| `bridge_highway_segment` | text | — | 0.48% | Section of the bridge or highway where the issue took place. |  |
| `taxi_pick_up_location` | text | — | 0.77% | Taxi pick-up location, for taxi complaints. |  |
| `vehicle_type` | text | — | 3.50% | Type of TLC vehicle, for taxi complaints. |  |
| `facility_type` | text | — | 5.44% | Type of city facility linked to the request, if available. |  |

### Socrata system fields

| Field | Socrata type (F1) | Cast target (N1) | Present (N1) | Meaning | Data quality notes |
|---|---|---|---|---|---|
| `:id` | — (not in F1) | — | 100% | Socrata system field; not described in F1. | Not measured; `compare_snapshots` does not compare it ([System fields](#system-fields)). |
| `:version` | — (not in F1) | — | 100% | Socrata system field; not described in F1. | Not measured; `compare_snapshots` does not compare it ([System fields](#system-fields)). |
| `:created_at` | — (not in F1) | TIMESTAMPTZ, 0 failed | 100% | When the row was created in the dataset, in UTC: its first publication, or a deletion and new insert, which cannot be told apart ([System fields](#system-fields)). | Set per publication batch ([Daily publication pattern](#daily-publication-pattern)). |
| `:updated_at` | — (not in F1) | TIMESTAMPTZ, 0 failed | 100% | Time of the last touch of the row, in UTC; the watermark of [ADR 0012](adr/0012-incremental-ingestion.md), decision a. | Keeps only the last touch ([System fields](#system-fields)). |

### Computed region fields

| Field | Socrata type (F1) | Cast target (N1) | Present (N1) | Meaning | Data quality notes |
|---|---|---|---|---|---|
| `:@computed_region_f5dn_yrer` | number | INTEGER, 0 failed | 98.72% | Polygon of the dataset Community Districts (`f5dn-yrer`) that contains `location`; added automatically by the portal. | Present in 46 fewer rows than `location` (N1). |
| `:@computed_region_yeji_bk3q` | number | INTEGER, 0 failed | 98.72% | Polygon of the dataset Borough Boundaries (`yeji-bk3q`) that contains `location`; added automatically by the portal. | Present in 46 fewer rows than `location` (N1). |
| `:@computed_region_sbqj_enih` | number | INTEGER, 0 failed | 98.72% | Polygon of the dataset Police Precincts (`sbqj-enih`) that contains `location`; added automatically by the portal. | Present in 46 fewer rows than `location` (N1). |
| `:@computed_region_92fq_4b7q` | number | INTEGER, 0 failed | 98.72% | Polygon of the dataset City Council Districts (`92fq-4b7q`) that contains `location`; added automatically by the portal. | Present in 46 fewer rows than `location` (N1). |
