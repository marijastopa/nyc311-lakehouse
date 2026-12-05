# 0012. Incremental ingestion by a watermark on :updated_at

- Status: Proposed
- Date: 2026-12-04
- Supersedes: [0006](0006-daily-batch-ingestion.md)

TODO(2026-12-07): complete with the measurement days 2026-12-05 to 2026-12-07, then decide whether the status becomes Accepted.

## Context

ADR 0006 chose a daily batch with a watermark on `:updated_at`, to be validated in Phase 1 (#9), and a fallback that re-pulls the last 60 days by created date. The measurements of #9 show the following. Every number is tagged with its source (S1 to S6, listed at the end).

- **One large daily publication touches rows of all ages.** On each measured day, one batch (one exact `:updated_at` value) of about 532,000 to 536,000 rows was published at about 02:33 UTC: 531,552 rows at 02:32:44.527Z on 2026-12-02, 531,946 at 02:33:02.204Z on 2026-12-03 and 535,670 at 02:33:04.398Z on 2026-12-04 (S1). Including the smaller batches, 543,908, 544,606 and 547,982 rows were touched on those days (S1). The rows touched on 2026-12-04 reach back to `created_date` 2020-01-01 (S2); 238,839 of them were more than 365 days old (S2).
- **New records arrive in separate, later batches.** The rows that are new by `:created_at` came in a few batches 6 to 13 minutes after the large batch: at 02:45:41 to 02:45:44 UTC on 2026-12-02, 02:39:24 to 02:39:26 on 2026-12-03 and 02:46:22 to 02:46:25 on 2026-12-04 (S1). On 2026-12-04 there were 12,265 new rows (S2); the total `count(*)` grew by exactly 12,265 between 2026-12-03 and 2026-12-04 (S1). Of these new rows, 12,027 (98.1%) were 1 or 2 days old by `created_date` (S2).
- **`:updated_at` keeps only the last touch.** The batch of 2026-12-03 02:33:02.204Z had 531,946 rows on 2026-12-03 and 11,099 rows on 2026-12-04 (S1): most of its rows were touched again by the next publication and now carry the newer `:updated_at`. A past day therefore cannot be measured or re-read by its own `:updated_at` value.
- **Most touched rows do not change.** Comparing the same rows before and after one publication: 9,539 of 88,450 rows aged 3 to 30 days changed in at least one non-system field (10.8%; S4), and 21 of 92,449 rows aged 61 to 365 days (all of them 305 to 335 days old, January 2026) changed (S3).
- **Old records still change.** The 21 changes at ages 305 to 335 days (S3) are real changes to requests far older than 60 days.
- **`created_date` can change.** In the publication of 2026-12-03, `created_date` changed in 4,087 of the compared rows, together with similar counts for `complaint_type` (4,087), `landmark` (4,087) and `descriptor` (4,088) (S4). An ad hoc inspection, not a committed tool, attributes this to a re-publication of HPD records; see `docs/data-dictionary.md`.
- **Queries are slow and copies are inconsistent.** A single `count(*)` took up to 109,193 ms in a scheduled measurement (S1). Backend copies can lag a full batch for hours and announce it in `x-soda2-data-out-of-date` (`docs/source-measurements.md`). On 2026-12-05, during a `measure_updates` run from 10:18:56 to 10:35:22 UTC, no copy was current: all 200 answers, 109 from `pg14-c` and 91 from `pg13-a`, listed the dataset in that header and were rejected, so 20 of the 21 queries failed after 10 attempts each; the remaining query failed with a read timeout after 618 s (S6).

## Decision

The daily increment is loaded by a watermark on `:updated_at`:

- **a. Watermark.** Each run will read the rows with `:updated_at >= W`, where W is the last committed watermark. The comparison is inclusive, so the rows of the last loaded batch are read again. The watermark will be advanced only after the load is committed. A missed day needs no special handling: every row touched since W has an `:updated_at` later than W, whichever day it was touched.
- **b. Fail closed on backend copies (R0).** Only answers whose `x-soda2-data-out-of-date` does not list the dataset will be accepted (`soda.out_of_date_state` is `current`); other answers will be retried. When no backend copy is current, retries within a run do not help (S6). The run will then be deferred and retried later, the watermark will not be advanced, and an alert will be raised if no current copy is available within a time limit to be set in the implementation phase.
- **c. Merge by `unique_key` across the whole table**, never by partition plus key. `created_date` can change when the publisher re-publishes a record, so a row can move between `created_date` partitions.
- **d. Detect real changes by comparing the non-system fields** (for example with a content hash), because most touched rows do not change.
- **e. Slow queries are expected.** Timeouts and retries are part of the design: one `count(*)` took up to 109 s (S1), and the client's read timeout is 120 s (`DEFAULT_TIMEOUT` in `ingestion/soda.py`).

Carried over from ADR 0006 unchanged: ingestion runs as a daily batch (no streaming); the initial load comes from the CSV export for 2020 to present, and 2010 to 2019 is added in Phase 8; raw API pages are stored in bronze as JSON Lines under `raw/311/ingest_date=YYYY-MM-DD/`.

## Consequences

**Positive**

- Real changes to old records are captured, at any age.
- A missed or failed run is caught up by the next run without a backfill command.
- Re-running with the same watermark reads the same rows again, and the merge by `unique_key` keeps the result idempotent.

**Negative**

- Every run reads the whole daily publication, about 544,000 to 548,000 rows (S1), although about 10% of the young rows (S4), and far fewer of the old ones (S3), change.
- The run depends on a current backend copy. When no copy is current, as throughout a 16-minute run on 2026-12-05 (S6), the load is deferred and silver stays at the previous publication until a copy is current; the deferral logic and the alert add to the implementation.
- The real-change share is known only for two age windows (see Open questions).

## Alternatives considered

- **The 60-day fallback of ADR 0006** (re-pull the last 60 days by `created_date` every day). It would miss real changes to older requests, such as the 21 changes at ages 305 to 335 days (S3), and it would read more rows per day than the watermark. *Estimate*: 60 × 12,265 = 735,900 to 60 × 12,626 = 757,560 rows per day, from the daily growth of `count(*)` on 2026-12-04 (12,265) and 2026-12-03 (12,626) (S1), assuming constant daily inserts. The watermark read 547,982 rows on 2026-12-04 and 544,606 on 2026-12-03 (S1), so the fallback would read about 34% (2026-12-04) to 39% (2026-12-03) more.
- **A full daily reload through the API.** *Estimate*: 23,366,508 rows (S1) in pages of 10,000 is 2,337 pages; at the documented 40 s for a 10,000-row page (`ingestion/soda.py`, S5) that is about 93,000 s, or 26 hours per run; at the 11 minutes for 35 pages of the January sample download (`docs/data-dictionary.md`, S5), about 19 s per page, it would still be about 12 hours. It would also download roughly 41 GB per day (the extrapolation in `docs/data-dictionary.md`, S5).
- **Merging by partition plus key**: rejected by c, because rows can move between `created_date` partitions.

## Open questions

- The age distribution of real changes for 31 to 60 days and for more than 365 days is not measured, and 61 to 365 days only for ages 305 to 335 days (S3). TODO(2026-12-07)
- Only two publications were compared (2026-12-02 and 2026-12-03, S3 and S4). TODO(2026-12-07)
- Whether the re-publication with a changed `created_date` repeats is unknown. TODO(2026-12-07)
- Where the watermark is stored is decided in the implementation phase.
- Deleted records: a row that disappears from the source has no new `:updated_at`, so the watermark cannot see it. Whether and how often the source deletes records is not measured.
- Reading about 548,000 rows by offset paging while backend copies differ can duplicate or skip rows (#26). How the load verifies completeness (for example a final `count(*)` and a unique-key check, as `ingestion/download_sample.py` does) is not decided.
- How often, and for how long, no backend copy is current is not measured; S6 is a single run. This sets the time limit for the alert in b. TODO(2026-12-07)

## Sources

The files under `data/` are git-ignored; the commands regenerate them where that is possible. The scheduled measurements are on the `measurements` branch (`git fetch origin measurements`).

| | Tool | Run (UTC) | Revision | Command or location |
|---|---|---|---|---|
| S1 | `measure_source` (scheduled workflow) | 2026-12-02 19:50:05, 2026-12-03 11:45:14, 2026-12-03 15:58:55, 2026-12-04 08:00:05 | `fe5aa9d`, `29bfbc8`, `0fb4708`, `0fb4708` | `git show origin/measurements:erm2-nwe9/2026/12/<run>.json`, with `<run>` = `2026-12-02T195005Z`, `2026-12-03T114514Z`, `2026-12-03T155855Z`, `2026-12-04T080005Z`. Past runs cannot be regenerated. |
| S2 | `measure_updates` | 2026-12-04 15:29:33 | recorded as `02db3ea-dirty`; the code that ran is that of `6444932` (#36) | `uv run python -m ingestion.measure_updates --start 2026-12-04 --end 2026-12-04 --output data/measurements/updates/2026-12-04_2026-12-04.json`. A rerun gives different numbers, because rows are touched again. The run was made from the working tree before the commit, but `ingestion/measure_updates.py` (blob `b7ccf10`) and `ingestion/cli.py` (blob `d10814c`) were byte-identical to the files in `6444932`; check with `git rev-parse 6444932:ingestion/measure_updates.py` and `git rev-parse 6444932:ingestion/cli.py`. The reviewed diff that records these blobs was made at 15:26:45 UTC, no file changed before the run, and all other modules were unchanged (`git diff --stat 02db3ea 6444932 -- ingestion/` lists only these two files). |
| S3 | `compare_snapshots` | 2026-12-04 | `8d696ad` (regenerated byte-identical) | `uv run python -m ingestion.compare_snapshots --before data/sample/erm2-nwe9_2026-01-01_2026-02-01.jsonl --after data/q6/changed_since_snapshot.jsonl --output data/compare/q6.json`; before sha256 `3f10340b6c8251a01e4833c8e5985c5a370f4001b840c203613cf5a71eb9f38f`, after sha256 `be33acac210c3b76753c8578a868e1cd98fe9bf0397b06b7bc21c3b9e4a2ce4a` |
| S4 | `compare_snapshots` | 2026-12-04 | `8d696ad` (regenerated byte-identical) | `uv run python -m ingestion.compare_snapshots --before data/q6b/erm2-nwe9_2026-11-15_2026-12-01.jsonl --after data/q6b/changed_since_snapshot.jsonl --output data/compare/q6b.json`; before sha256 `2beccf7aac4ad2461138cfa3ea4717537325f60be773ce3d68576651acb4b150`, after sha256 `52a614155c7c4bd81a1617dce89a0c978d08bc2fbeecdde16eecb907b0c865e5` |
| S5 | documented timings | 2026-12-01 | — | the comment above `DEFAULT_TIMEOUT` in `ingestion/soda.py`; "Sample download (January 2026)" in `docs/data-dictionary.md` |
| S6 | `measure_updates` | 2026-12-05 10:18:56 to 10:35:22 | `8d696ad` | `uv run python -m ingestion.measure_updates --start 2026-12-05 --end 2026-12-05 --output data/measurements/updates/2026-12-05_2026-12-05.json`. No result for the day: every answer came from a stale copy, and the run exited with code 1. Details in `docs/source-measurements.md`. |

How the comparison inputs were produced, and the limits of that, is described in `docs/source-measurements.md`, section "Update batches and changed rows (#9)".
