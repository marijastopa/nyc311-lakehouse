# Source measurements

Automated, repeated measurements of the NYC 311 source on NYC Open Data, collected every three hours by the GitHub Actions workflow `measure-source` (#18).

## Purpose

Daily ingestion (ADR 0006, #9) depends on when the portal publishes new data and on how consistently the SODA3 API answers. Manual probes on 2026-12-02 showed that the API is served by backend copies that are not always in sync, so a single query is not a reliable observation. `:updated_at` keeps only the last change of a record, so a day that is not measured cannot be reconstructed later. The measurements are therefore taken on a schedule, every answer is repeated and stored as returned, and the analysis happens later in a notebook.

Research questions:

| | Question | In scope |
|---|---|---|
| RQ1 | When are the daily batches published, and how large are they? | yes |
| RQ2 | How long do backend copies stay inconsistent after a batch, and how often does a request hit a lagging copy? | yes |
| RQ3 | Does the historical dataset `76ig-c548` still change? | yes |
| RQ4 | What share of the rows touched by a batch actually changes content? | no: measured later by the Phase 3 pipeline with content hashes |

## What is measured

Each run measures both datasets, `erm2-nwe9` (2020 to present) and `76ig-c548` (2010 to 2019), one after the other. Per dataset, three sections are sampled in this order:

| Section | Query | Samples per run |
|---|---|---|
| freshness | `SELECT max(:updated_at) AS m_<tag>_<n>` | 10 |
| count | `SELECT count(*) AS c_<tag>_<n>` | 2 |
| batches | `SELECT :updated_at AS t_<tag>_<n>, count(*) AS n_<tag>_<n> WHERE :updated_at > '<run start − 30 h>' GROUP BY :updated_at ORDER BY :updated_at` | 10 |

- `<tag>` is the run start in UTC (for example `20261202t181700z`) and `<n>` the sample number.
- The sample counts are fixed and never depend on the answers. The reasons for 10 batch samples and only 2 count samples are given in the module docstring of `ingestion/measure_source.py`.
- The batch profile covers the last 30 hours. One page holds up to 10,000 groups; a full page is flagged as `truncated`.
- A run has a budget of 10 minutes. Samples that would start later are recorded as skipped.

**Cache bypass.** The API answers identical query text from a per-copy query cache (`x-soda2-cached: true` on repeats). Every sample therefore uses column aliases that are unique to the run and the sample, so that answers do not come from the cache; the recorded `x-soda2-cached` shows whether this held. This is deliberate: a cached answer would hide exactly the inconsistency being measured.

**Schedule.** Every 3 hours at minute 17 UTC (`17 */3 * * *`), plus manual runs (`workflow_dispatch`).

**File format.** Every run writes one JSON file per dataset (schema version 1). The source of truth for every field is the module docstring of `ingestion/measure_source.py`. In short:

- The top level holds `dataset_id`, `revision` (the commit that ran), `started_at` (the run start, also in the file name), `finished_at`, `lookback_since`, and `settings`, which holds every parameter that shapes the run, so files with different settings cannot be mixed up.
- `freshness`, `count` and `batches` each hold an ordered list of samples.
- Every sample has `sample`, `started_at`, `elapsed_ms`, the exact `query` and `meta` (allowlisted response headers), followed by `value` and `empty`, `truncated` and `batches`, or `error`.

Abridged example from the manual run on 2026-12-02 14:50 UTC. That run still used 5 count samples, which its `settings` record:

```json
{
  "schema_version": 1,
  "dataset_id": "erm2-nwe9",
  "revision": "fb1ed4530fc6301c9a791c911b222555a0d73145",
  "started_at": "2026-12-02T14:50:19.521Z",
  "finished_at": "2026-12-02T14:55:15.536Z",
  "lookback_since": "2026-12-01T08:50:19.521Z",
  "settings": {"freshness_samples": 10, "count_samples": 5, "batch_samples": 10,
               "lookback_hours": 30, "max_minutes": 10, "batch_page_size": 10000},
  "freshness": {"samples": [
    {"sample": 1, "started_at": "2026-12-02T14:50:19.521Z", "elapsed_ms": 748,
     "query": "SELECT max(:updated_at) AS m_20261202t145019z_1",
     "meta": {"x-soda2-secondary": "pg.pg13-a-fedramp-prod", "x-soda2-cached": "false",
              "x-soda2-data-out-of-date": "[]", "…": "…"},
     "value": "2026-12-02T02:45:44.355Z", "empty": false}
  ]},
  "count": {"samples": [
    {"sample": 1, "elapsed_ms": 90709, "query": "SELECT count(*) AS c_20261202t145019z_1",
     "meta": {"…": "…"}, "value": 23341617, "empty": false, "…": "…"}
  ]},
  "batches": {"samples": [
    {"sample": 3, "elapsed_ms": 598, "meta": {"…": "…"}, "truncated": false,
     "batches": [{"updated_at": "2026-12-02T02:32:44.527Z", "rows": 531552},
                 {"updated_at": "2026-12-02T02:45:34.776Z", "rows": 1}, "…"], "…": "…"}
  ]}
}
```

The example comes from a local run with uncommitted changes, so its `revision` is the commit those changes were based on, not exactly the code that ran.

## Where the data lives

- **Branch:** `measurements`, an orphan branch that holds data only. Code and documentation stay on `main`.
- **Layout:** `<dataset>/<YYYY>/<MM>/<run start as YYYY-MM-DDTHHMMSSZ>.json`, for example `erm2-nwe9/2026/12/2026-12-02T181700Z.json`.
- **Commits:** one per run, `chore(measurements): add run <run start>`, made by `github-actions[bot]`. The bot commits are unsigned; only the initial commit, which adds the branch README, is signed.
- **Integrity:** the workflow never changes a published file; it refuses to overwrite a file with different content. The `measurements` ruleset blocks force pushes and deletion of the branch for everyone, including the owner ([repository settings](repository-settings.md), ADR 0011).

**Reading the data locally.** Never check out `measurements` in the main working tree. It is an orphan branch, so a checkout would remove every tracked file from the working tree while leaving ignored files such as `.envrc.local` and `data/` in place. Instead:

```bash
git fetch origin measurements
```

Option 1, a snapshot under `data/` (git-ignored), convenient for notebooks:

```bash
mkdir -p data/measurements/branch
git archive origin/measurements | tar -x -C data/measurements/branch
```

Option 2, a separate worktree outside the repository folder. Read the files in `../nyc311-measurements-read`, then remove the worktree:

```bash
git worktree add --detach ../nyc311-measurements-read origin/measurements
git worktree remove ../nyc311-measurements-read
```

## Which fields answer which question

| Question | Fields |
|---|---|
| RQ1: publication time and size | `batches[].updated_at` and `batches[].rows` from the first run after a batch; freshness `value`; sample `started_at` |
| RQ2: inconsistency between copies | `meta.x-soda2-secondary`, `meta.x-soda2-data-out-of-date`; freshness and count `value` per copy over time; `empty` answers; sample `started_at` |
| RQ3: changes to `76ig-c548` | the `76ig-c548` files: freshness `value`, count `value`, `batches` |
| Run quality (all questions) | `error`, skipped samples, `elapsed_ms`, `truncated`, `meta.x-soda2-cached`, `settings`, `revision` |

## Observations on 2026-12-02

These are observations from manual probes and two manual runs of the script on one day, not documented behaviour.

- **Backend copies.** Answers came from two backend copies, `pg.pg13-a-fedramp-prod` and `pg.pg14-c-fedramp-prod` (header `x-soda2-secondary`). pg13-a had the current data. pg14-c was one daily batch behind `erm2-nwe9` for more than 10 hours. Copy names are labels: which copy lags can change.
- **Out-of-date header.** In a probe of 20 requests for `erm2-nwe9`, pg14-c answered 9 times, all 9 with `x-soda2-data-out-of-date: ["erm2-nwe9"]`, and pg13-a answered 11 times, all 11 with `[]`. In the manual runs, pg14-c sent the flag on `max(:updated_at)`, on `count(*)` and on the batch query. The flag is per dataset: for `76ig-c548` the same copy pg14-c sent `[]` and the same values as pg13-a.
- **Query cache.** Repeating identical query text returned `x-soda2-cached: true` on the same copy. Changing only the column alias returned `cached: false` on all 10 probe requests. In the two manual runs, all 86 samples (both datasets, 18 per dataset in the first run and 25 in the second) recorded `x-soda2-cached: false`.
- **Empty batch lists.** In one run all 3 batch samples of `erm2-nwe9` hit pg14-c and returned an empty list, because that copy's newest change was older than the 30-hour window. An empty list from a copy flagged out of date is a valid answer: the headers explain why it is empty.
- **Batch profile.** In the second run, 3 of 10 batch samples came from pg13-a, each with 24 groups and 543,908 rows. That matches the earlier manual batch measurement exactly.
- **Duration.** A full `count(*)` on `erm2-nwe9` took 2.1 to 128.1 s across both manual runs (2.1 to 44.3 s in the first), including one read timeout followed by a successful retry. In the second run, which used 5 count samples, `count(*)` took about 80% of the run time. Freshness and batch samples took 0.2 to 1.4 s, apart from two outliers: 16.7 s (the first request of the first run) and 32.9 s (freshness sample 2 of the second run, answered by pg14-c).
- **History dataset.** `76ig-c548`: last change (`max(:updated_at)`) 2025-12-24T20:34:02.526Z; `count(*)` 22,613,917 on both copies.

## Observations on scheduled runs

- **No scheduled runs while the repository was private.** From 2026-12-02 19:50 UTC until the repository became public on 2026-12-03, GitHub created no schedule-triggered run of `measure-source` (the Actions API returned `total_count` 0 for `event=schedule`), although the workflow was active and runs started with `workflow_dispatch` worked. Disabling and re-enabling the workflow did not help. Community reports from 2026 describe the same for private repositories on the free plan; GitHub's documentation does not state it. The cause is unconfirmed.

## Methodology and limitations

- **Batch sizes are lower bounds.** `:updated_at` keeps only the last change of a record. A record that changes again in a later batch disappears from the earlier batch's group. RQ1 therefore uses, for each batch, the first run after its publication.
- **Three-hour resolution.** A batch is seen up to three hours after publication, and a short inconsistency between copies can fall between two runs.
- **Scheduled runs can be late or missing.** GitHub may delay scheduled runs, especially at the start of an hour, and may drop them under high load. `started_at` in each file is the real time of the run; the schedule is not.
- **Gap at the start.** From 2026-12-02 19:50 UTC until the first scheduled run, the branch contains only manually started runs (see "Observations on scheduled runs").
- **Inactivity rule for public repositories.** "In a public repository, scheduled workflows are automatically disabled when no repository activity has occurred in 60 days" (GitHub docs). The 60 days count from the last repository activity, so 2027-02-01 (60 days after the switch to public on 2026-12-03) is only the earliest possible date. A merge to `main` very likely counts as activity, but the docs do not define activity, and it is unknown whether the bot commits to `measurements` count.
- **Outliers in `elapsed_ms`.** Individual samples can take much longer than usual for reasons not visible to the client (32.9 s for a freshness sample on 2026-12-02). The first sample of a run also includes connection setup.
- **`revision` is exact only for workflow runs.** The workflow checks out a commit and records it. A local run records `HEAD` and cannot see uncommitted changes.
- **Retries are not visible in the files.** The client retries transient failures, and `elapsed_ms` includes those retries. A retry shows up only indirectly (for example `elapsed_ms` above 120,000, the read timeout) and in the workflow logs, which GitHub deletes after its retention period. Recording attempts per sample would need a client change and is deliberately out of scope.
- **The independence assumption.** The figures "3 batch samples miss the current copy in about 1 run in 8, 10 samples in about 1 run in 1,000" assume that each request reaches a copy independently, with probability one half. If requests stick to one copy, for example over a reused connection, misses are more likely. The data itself (`x-soda2-secondary` per sample) shows whether the assumption holds.
- **Undocumented headers.** The `x-soda2-*` headers are undocumented. Their meanings come from the observations above, they are recorded as data, and the measurement never relies on them.
- **Single page per batch sample.** A full page is flagged as `truncated` instead of being followed by more pages, because further pages could come from a different copy.

## Update batches and changed rows (#9)

Two further tools answer the question of #9, how big the daily update batches are and how old the really changed records are. The decision they support is [ADR 0012](adr/0012-incremental-ingestion.md); its "Sources" table (S1 to S14) gives the run, revision and command behind every number below.

### Running the tools

`ingestion/measure_updates.py` measures whole UTC days of `:updated_at` with server-side aggregation: rows, batches, new rows per batch, and the age distribution of all touched rows and of the new rows. It calls the API (it needs the app token), rejects answers from a backend copy that is stale or unknown and HTTP 400 answers that say no copy can serve the query, and sends 21 queries per day plus retries:

```bash
uv run python -m ingestion.measure_updates --start 2026-12-04 --end 2026-12-04 --output data/measurements/updates/2026-12-04_2026-12-04.json
```

`ingestion/compare_snapshots.py` compares two local JSONL snapshots on `unique_key` and counts the rows whose non-system fields changed, by age relative to the publication day. It works offline and records the size, row count and sha256 of both inputs:

```bash
uv run python -m ingestion.compare_snapshots --before data/q6b/erm2-nwe9_2026-11-15_2026-12-01.jsonl --after data/q6b/changed_since_snapshot.jsonl --output data/compare/q6b.json
```

`--ignore-field NAME` (repeatable) excludes a field from "changed"; the per-field counts still include it.

Both tools refuse to replace an existing `--output` file and exit with code 2 unless `--overwrite` is given.

### How the comparison inputs were produced

| File | Rows | sha256 | How it was produced |
|---|---|---|---|
| `data/sample/erm2-nwe9_2026-01-01_2026-02-01.jsonl` | 348,558 | `3f10340b6c8251a01e4833c8e5985c5a370f4001b840c203613cf5a71eb9f38f` | `ingestion/download_sample.py` with its default arguments, as described in `docs/data-dictionary.md` ("Sample download (January 2026)"), including the passed count and duplicate checks. The file was saved on 2026-12-01 about an hour before that code was committed (`d2757f6`), so the exact code that ran is not recorded. |
| `data/q6b/erm2-nwe9_2026-11-15_2026-12-01.jsonl` | 176,942 | `2beccf7aac4ad2461138cfa3ea4717537325f60be773ce3d68576651acb4b150` | The file name follows the naming of `download_sample.py` (`--start 2026-11-15 --end 2026-12-01`), but the file contains 32 duplicate `unique_key` values, which the verification of `download_sample.py` rejects (it then keeps `<out>.part` and exits with 1). It is therefore not a verified output of that tool, and how it was finalised is not recorded. Saved on 2026-12-02. |
| `data/q6/changed_since_snapshot.jsonl` | 92,449 | `be33acac210c3b76753c8578a868e1cd98fe9bf0397b06b7bc21c3b9e4a2ce4a` | An ad hoc download; no committed tool filters by `:updated_at`. It holds January 2026 requests (by `created_date`), all with `:updated_at` on 2026-12-02. The query is not recorded. |
| `data/q6b/changed_since_snapshot.jsonl` | 88,706 | `52a614155c7c4bd81a1617dce89a0c978d08bc2fbeecdde16eecb907b0c865e5` | An ad hoc download, as above. It holds requests created from 2026-11-15 to 2026-11-30, all with `:updated_at` on 2026-12-03. The query is not recorded. |

The comparisons themselves are reproducible from these files (the outputs were regenerated byte-identically with the committed code, `8d696ad`), but the downloads that produced two of the four inputs are not.

### Results so far

**The 2026-12-04 run of `measure_updates`** (S2: run 2026-12-04 15:29:33 UTC). The output records revision `02db3ea-dirty`, because the run was made from the working tree before the commit. The code that ran is nevertheless that of `6444932` (#36): `ingestion/measure_updates.py` (blob `b7ccf10`) and `ingestion/cli.py` (blob `d10814c`) were byte-identical to the files in that commit. The reviewed diff that records these blobs was made at 15:26:45 UTC, no file changed before the run, and all other modules were unchanged. To check the blobs and that no other module differs:

```bash
git rev-parse 6444932:ingestion/measure_updates.py 6444932:ingestion/cli.py
git diff --stat 02db3ea 6444932 -- ingestion/
```

The table also holds the successful runs for 2026-12-05 (S8) and 2026-12-06 (S10), described below.

| Measure | 2026-12-04 (S2) | 2026-12-05 (S8) | 2026-12-06 (S10) |
|---|---|---|---|
| Rows touched | 547,982 | 551,045 | 554,718 |
| Batches | 25; the largest 535,670 rows at 02:33:04.398Z | 24; the largest 539,518 rows at 02:32:50.039Z | 22; the largest 543,313 rows at 02:33:03.869Z |
| New rows (`:created_at` on the day) | 12,265, all in batches between 02:46:18 and 02:46:25 UTC | 11,477, all in batches between 02:58:40 and 02:58:46 UTC | 11,364, all in batches between 03:03:11 and 03:03:22 UTC |
| Earlier rows | 535,717 | 539,568 | 543,354 |
| Oldest `created_date` touched | 2020-01-01T11:48:00.000 | 2020-01-01T11:48:00.000 | 2020-01-01T11:48:00.000 |
| New rows 1 or 2 days old | 12,027 (98.1%) | 11,277 (98.3%) | 11,241 (98.9%) |
| Oldest new `created_date` | 2026-11-23T00:24:59.000 | 2026-11-23T03:00:13.000 | 2026-09-15T06:36:42.000 (82 days) |
| Rejected answers (stale copy) | 0 | 10 | 9 |
| Checks | all passed | all passed | all passed |

**The 2026-12-01 to 2026-12-04 run** (run 2026-12-04 15:08:39 UTC, revision `02db3ea-dirty`). It used an earlier version of the script that was never committed in this form (six age buckets and a single count instead of the age distribution of new rows), so it is not a source for any decision. It shows how the earlier days shrink once their rows are touched again: re-measured on 2026-12-04, the days 2026-12-01, 2026-12-02 and 2026-12-03 had only 15,677, 13,649 and 11,101 rows left with that day's `:updated_at`.

**2026-12-05: no current copy** (S6: run 2026-12-05 10:18:56 to 10:35:22 UTC, revision `8d696ad`). The run produced no numbers for the day (`day_complete` false). Every one of the 200 answers listed the dataset in `x-soda2-data-out-of-date` and was rejected as stale, so 20 of the 21 queries failed with "no current answer in 10 attempts":

| Copy (`x-soda2-secondary`) | Answers | Rejected as stale | `last-modified` (GMT) |
|---|---|---|---|
| `pg.pg14-c-fedramp-prod` | 109 | 109 | 10:18:58 to 10:35:17 |
| `pg.pg13-a-fedramp-prod` | 91 | 91 | 10:19:24 to 10:35:22 |

`last-modified` followed the time of each answer: it equalled the `date` header in 90 of the 109 and 75 of the 91 answers and was never more than 25 s (`pg14-c`) or 40 s (`pg13-a`) earlier, so it does not show how far behind a copy was. All 200 answers had `x-soda2-cached: false`. The remaining query, `q5_oldest_created_date`, received no answer: it failed with `ReadTimeout` after 618.4 s in its first attempt. That fits the client's five attempts with a 120 s read timeout plus 15 s of backoff (`DEFAULT_MAX_ATTEMPTS`, `DEFAULT_TIMEOUT` and `backoff_delay` in `ingestion/soda.py`); the output records the elapsed time and the error, not the individual timeouts.

**2026-12-05, second attempt: no current copy** (S7: run 11:31:45 to 11:47:10 UTC, revision `8d696ad`). As in S6, all 200 answers, 118 from `pg14-c` and 82 from `pg13-a`, were rejected as stale; 20 queries failed with "no current answer in 10 attempts", and `q5_oldest_created_date` failed with `ReadTimeout` after 617.0 s in its first attempt.

**2026-12-05, third attempt** (S8: run 20:24:38 to 20:30:27 UTC, revision `8d696ad`). All 21 queries were answered by `pg14-c`; the 10 answers from `pg13-a` were rejected as stale. Results in the table above.

**2026-12-06, first attempt: no current copy and HTTP 400** (S9: run 09:01:39 to 09:11:27 UTC, revision `8d696ad`). All 103 answers that named a copy, 52 from `pg14-c` and 51 from `pg13-a`, were rejected as stale. 15 queries failed with HTTP 400 after 0 to 9 rejected answers: 14 with `soql.query-coordinator.no-secondaries-for-all-datasets` ("No secondaries in common for all datasets. Perhaps they need to be collocated.") and 1 with `soql.query-coordinator.no-secondaries-for-dataset` ("No secondaries available for dataset erm2-nwe9"). These answers carry only the `date` and `x-socrata-requestid` headers, no `x-soda2-secondary`. The client does not retry a 400 (`RETRY_STATUS_CODES` in `ingestion/soda.py`), so each such query ended at that answer. The other 6 queries failed with "no current answer in 10 attempts".

**2026-12-06, second attempt** (S10: run 21:08:20 to 21:12:22 UTC, revision `2b907ca`). All 21 queries were answered by `pg14-c`; the 9 answers from `pg13-a` were rejected as stale. Results in the table above.

**Cross-check with the scheduled runs** (S11). The batch lists of S8 and S10 are identical to those of every current-copy batch sample in the scheduled runs of 2026-12-05 20:37 and 2026-12-06 20:39 UTC (6 samples each). The total `count(*)` from a current copy grew from 23,366,508 (S1) to 23,377,985 (S11, 2026-12-05 20:39) and 23,389,349 (S11, 2026-12-06 20:39 to 20:41), by exactly the new rows of S8 and S10.

**2026-12-07: no current copy in three attempts** (S12: run 16:16:18 to 16:30:14 UTC; S13: run 20:02:18 to 20:19:36 UTC; S14: run 22:02:07 to 22:18:55 UTC; revision `2b907ca` for all three). None of the three runs produced numbers for the day (`day_complete` false), and every answer that named a copy was rejected as stale:

| Run | Rejected as stale (`pg14-c`, `pg13-a`) | "no current answer in 10 attempts" | HTTP 400 | `ReadTimeout` |
|---|---|---|---|---|
| S12 | 200 (148, 52) | 20 queries | 0 | `q5_oldest_created_date`, after 510.5 s |
| S13 | 140 (99, 41) | 12 queries | 8 queries, all `soql.query-coordinator.no-secondaries-for-all-datasets`, all `q6_new_age_*`, after 0 to 5 rejected answers | `q5_oldest_created_date`, after 634.2 s |
| S14 | 200 (152, 48) | 20 queries | 0 | `q5_oldest_created_date`, after 624.3 s |

All answers had `x-soda2-cached: false`. As in S9, the HTTP 400 answers carry only the `date` and `x-socrata-requestid` headers. At revision `2b907ca`, `measure_updates` ended a query at an HTTP 400 instead of repeating it with a new alias, as it does for a stale answer, so these queries made fewer attempts than the others; since schema version 2, it repeats them.

### Backend copies on 2026-12-05 to 2026-12-07 (observation)

Observed in S6 to S14, three days only. The scheduled runs of 2026-12-07 are not included. "Stale" means that the answer listed `erm2-nwe9` in `x-soda2-data-out-of-date`; "newest" is the `max(:updated_at)` that the copy answered in the scheduled runs. Numbers in parentheses are answers.

| Time (UTC) | Source | `pg14-c` | `pg13-a` | HTTP 400 |
|---|---|---|---|---|
| 2026-12-05 01:02 to 01:04 | S11 | current, newest 2026-12-04T02:46:24.999Z | current, newest 2026-12-04T02:46:24.999Z | 0 |
| 2026-12-05 10:18 to 10:35 | S6 | stale (109) | stale (91) | 0 |
| 2026-12-05 11:31 to 11:47 | S7 | stale (118) | stale (82) | 0 |
| 2026-12-05 12:08 to 12:18 | S11 | stale, newest 2026-12-04T02:46:24.999Z | stale, newest 2026-12-04T02:46:24.999Z | 0 |
| 2026-12-05 20:24 to 20:30 | S8 | current (21) | stale (10) | 0 |
| 2026-12-05 20:37 to 20:40 | S11 | current, newest 2026-12-05T02:58:46.856Z | stale, newest 2026-12-04T02:46:24.999Z | 0 |
| 2026-12-06 02:24 to 02:34 | S11 | current, newest 2026-12-05T02:58:46.856Z | stale, newest 2026-12-04T02:46:24.999Z | 1 (a `count(*)` sample, answered at 02:34:26) |
| 2026-12-06 09:01 to 09:11 | S9 | stale (52) | stale (51) | 15 of 21 queries |
| 2026-12-06 12:05 to 12:15 | S11 | stale, newest 2026-12-05T02:58:46.856Z | stale, newest 2026-12-05T02:32:50.039Z | 9 of 12 freshness and count samples |
| 2026-12-06 20:39 to 20:42 | S11 | current, newest 2026-12-06T03:03:22.438Z | stale (batch samples only, empty lists) | 0 |
| 2026-12-06 21:08 to 21:12 | S10 | current (21) | stale (9) | 0 |
| 2026-12-07 16:16 to 16:30 | S12 | stale (148) | stale (52) | 0 |
| 2026-12-07 20:02 to 20:19 | S13 | stale (99) | stale (41) | 8 of 21 queries |
| 2026-12-07 22:02 to 22:18 | S14 | stale (152) | stale (48) | 0 |

- **No copy current in the morning and around midday.** Every answer was stale from 10:18 to 12:18 UTC on 2026-12-05 (S6, S7, S11) and from 09:01 to 12:15 UTC on 2026-12-06 (S9, S11).
- **One copy current by the evening.** `pg14-c` was first seen current at 20:26:49 UTC on 2026-12-05 (S8) and at 20:39 UTC on 2026-12-06 (S11). It was not observed between 12:18 and 20:24 UTC on 2026-12-05, or between 12:15 and 20:39 UTC on 2026-12-06, so when it became current is not known.
- **No copy current on 2026-12-07.** In all three attempts, in the afternoon and evening from 16:16 to 22:18 UTC, every answer from either copy was stale (S12 to S14). The hours before 16:16 UTC were not observed by `measure_updates`.
- **One copy stayed stale.** `pg13-a` was last seen current at 01:04 UTC on 2026-12-05, before that day's publication (S11). From its first answer in S6 (10:20:04 UTC, `date` header) to its last answer in S10 (21:12:20 UTC on 2026-12-06), every answer was stale, about 35 hours. Its newest `:updated_at` was 2026-12-04T02:46:24.999Z until at least 02:27 UTC on 2026-12-06; at 12:05:51 UTC it was 2026-12-05T02:32:50.039Z, the large batch of 2026-12-05 without the later batches of that day (S11). On 2026-12-07 it was stale again in every answer (S12 to S14); it was not observed between 21:12 UTC on 2026-12-06 and 16:16 UTC on 2026-12-07. On 2026-12-02 the lagging copy was `pg14-c` (see "Observations on 2026-12-02"); copy names are labels.
- **Transient HTTP 400.** The codes `soql.query-coordinator.no-secondaries-for-all-datasets` and `soql.query-coordinator.no-secondaries-for-dataset` came for valid queries, both while no copy was current (S9; S11 at 12:05; S13) and once in a run in which `pg14-c` answered as current (S11 at 02:24): the 400 came at 02:34:26 UTC, two minutes after `pg14-c`'s last current answer at 02:32:24 and one minute after the large batch of 2026-12-06 (02:33:03.869Z, S10). The same queries were answered at other times, so they are transient, not invalid queries (#26). These answers name no copy.

**The two comparisons** (S3 and S4; both runs without and with `--ignore-field intersection_street_1 --ignore-field intersection_street_2` gave the same counts):

| Comparison | Publication day | Age | Compared | Changed | Share |
|---|---|---|---|---|---|
| January sample vs. `q6` (S3) | 2026-12-02 | 61-365d (all 305 to 335 days) | 92,449 | 21 | 0.02% |
| `q6b` snapshot vs. `q6b` changes (S4) | 2026-12-03 | 3-7d | 50,645 | 6,041 | 11.9% |
| | | 8-30d | 37,805 | 3,498 | 9.2% |
| | | all | 88,450 | 9,539 | 10.8% |

In the second comparison, 224 rows were new (their key was not in the snapshot) and 32 were ambiguous (different duplicates in the snapshot) (S4). The most frequently changed fields were `resolution_action_updated_date` (9,405), `closed_date` (7,725), `resolution_description` (6,301) and `status` (5,400) (S4).

### Limitations

- **Two narrow age windows.** The comparisons cover only ages 3 to 30 days (S4) and 305 to 335 days (S3). Real changes at 31 to 60 days, at most of 61 to 365 days and at more than 365 days are not measured.
- **Two publications.** Each comparison covers one publication (2026-12-02 and 2026-12-03).
- **Inputs without a recorded command.** Two of the four comparison inputs were ad hoc downloads, and the third is not a verified output of `download_sample.py` (see the table above). Which backend copy answered those downloads was not recorded either.
- **A past day cannot be measured again with the same result**, because `:updated_at` keeps only the last touch. S2 therefore rests on the provenance above (its files are byte-identical to `6444932`), not on a rerun.
- **Three days of `measure_updates` with the committed query set (schema version 1)** (2026-12-04 to 2026-12-06), none complete when it was measured (`day_complete` false). On each day the publication had finished more than 12 hours earlier (S2, S8, S10). The three attempts for 2026-12-07 gave no result (S12 to S14).
- **Backend copies are seen only at the run times.** The table of backend copies above shows snapshots; what the copies answered between the runs is not known.

### Measurement days

| Day | `measure_updates` (committed version) | Rows touched | Large batch | New rows | New-row batches (UTC) | New rows 1 or 2 days old |
|---|---|---|---|---|---|---|
| 2026-12-05 | S6 and S7 failed (no current copy); S8 succeeded | 551,045 | 539,518 at 02:32:50.039Z | 11,477 | 02:58:40 to 02:58:46 | 11,277 (98.3%) |
| 2026-12-06 | S9 failed (stale copies and HTTP 400); S10 succeeded | 554,718 | 543,313 at 02:33:03.869Z | 11,364 | 03:03:11 to 03:03:22 | 11,241 (98.9%) |
| 2026-12-07 | S12, S13 and S14 failed (no current copy; HTTP 400 in S13) | no result | — | — | — | — |

## Responsible API use

- The cache bypass is deliberate: it is the only way to see what each copy currently answers. The load is kept small.
- A run makes 22 requests per dataset (10 + 2 + 10). That is 44 per run and about 352 a day at 8 runs, of which 32 are full `count(*)` queries, plus occasional retries. The count was reduced to 2 samples per dataset mainly because it is the expensive query.
- Every request carries the project's app token (`X-App-Token`), so the requests are identifiable as one client.

## Observation window

The measurement runs until **2027-01-31**. Then the data is reviewed, and the measurement is either stopped or thinned out, for example with fewer runs a day or without `76ig-c548`.

## Workflow security

- **Two jobs with least privilege.** The workflow has no permissions by default.
  - `measure` has `contents: read` and gets the API token from the GitHub environment `nyc-open-data`, whose deployment branches are limited to `main`; only the one step that runs the script sees it. It installs no dev dependencies, uses no cache, and keeps no Git credentials (`persist-credentials: false`).
  - `publish` has `contents: write` and never sees the API token.
- **No repository code in the job that can write.** `publish` checks out only the `measurements` branch and runs only pinned actions and the inline script from the workflow file. It treats the artifact as data: only file paths that match the layout are accepted, each file is added by name, and it never changes a published file. The artifact is downloaded before the checkout that stores the push credential.
- **Pinned actions.** All actions are pinned by commit SHA.
- **Token limited to `main`.** The token is a secret of the environment `nyc-open-data`, not a repository secret, so a run started from any other branch does not get it. Repository rulesets without bypass actors keep the write token of `publish` away from `main` (ADR 0011). Settings and order of operations: [repository settings](repository-settings.md).
- **Workflow linting.** actionlint and zizmor (`--offline`, default, pedantic and auditor personas) were clean on 2026-12-03. Running them automatically in pre-commit and CI is tracked in #27.

## Operations

### Create the `measurements` branch (once)

Use a separate worktree outside the repository folder, so that no ignored file (`.envrc.local`, `data/`) can end up in the branch. This needs git 2.42 or later for `--orphan`. Start in the repository root:

```bash
git fetch origin
git worktree add --orphan -b measurements ../nyc311-measurements
cd ../nyc311-measurements
```

Write `README.md` with the text from the appendix, then add it. `git status` must list only `README.md`:

```bash
git add -- README.md
git status
```

Commit and push:

```bash
PRE_COMMIT_ALLOW_NO_CONFIG=1 git commit -m "docs: initialise the measurements branch"
git push -u origin measurements
```

Then go back to the repository root and remove the worktree:

```bash
git worktree remove ../nyc311-measurements
```

`PRE_COMMIT_ALLOW_NO_CONFIG=1` is needed because the shared pre-commit hook finds no `.pre-commit-config.yaml` on the orphan branch.

With git older than 2.42: run `git worktree add --detach ../nyc311-measurements`, then `git switch --orphan measurements` inside it, and continue as above.

### Set the secret

The token is a secret of the environment `nyc-open-data` (deployment branches: `main` only). Create the environment first, as described in [repository settings](repository-settings.md#order-of-operations-for-the-environment-29). The command prompts for the value without echoing it:

```bash
gh secret set NYC_OPEN_DATA_APP_TOKEN --env nyc-open-data
```

### Trigger a run

The workflow must be on `main`.

```bash
gh workflow run measure-source.yml
gh run list --workflow measure-source.yml --limit 3
gh run watch <run-id>
```

### Check the first run

- Both jobs are green, and the run summary shows a table with 6 rows (2 datasets × 3 sections) and no errors.
- The artifact keeps the layout: after `gh run download <run-id> --dir /tmp/measurements-check`, the files are under `<dataset>/<YYYY>/<MM>/`.
- `publish` downloaded the artifact by its ID, which needs no extra permission.
- The push arrived: `git fetch origin measurements && git log --oneline -3 origin/measurements` shows `chore(measurements): add run …` with two files.
- The run stays well within the 10-minute budget (see `finished_at` and `elapsed_ms`).

### When a run fails

- **Exit code 1** (`measure` fails with "measure_source exited with 1"): a section had no answer at all, or a file could not be written. The files that were written are still published. Check the run summary and the `error` fields. A single failed run is data; repeated failures need a look at the API or the workflow.
- **Exit code 2:** configuration error. Nothing was measured or published. Usually the secret is missing or empty: set it again with `gh secret set NYC_OPEN_DATA_APP_TOKEN --env nyc-open-data`.
- **`measure` does not start** (environment protection): the job fails within seconds, before any step, with an annotation such as "Branch "chore/harden-public-repo" is not allowed to deploy to nyc-open-data due to environment protection rules." The run was started from a branch other than `main`, which the environment `nyc-open-data` does not allow. This is intended; start it from `main`.
- **Timeout** (`measure` cancelled after 45 minutes): nothing is published for that run. The next scheduled run starts normally. Repeated timeouts mean the API is very slow; see the `elapsed_ms` values of recent runs.
- **Publish errors** (nothing was pushed; the artifact is kept for 7 days):
  - "Branch 'measurements' does not exist": create it as described above, then re-run the failed jobs with `gh run rerun <run-id> --failed`.
  - "Unexpected file in the artifact": the script's output layout and the path pattern in the workflow disagree. Fix that in a pull request.
  - "… is already published with different content": the workflow refuses to overwrite it. Find out how two different files got the same name before doing anything else.
  - A push still rejected after one rebase: re-run the failed jobs.

### Capture the scheduled runs

`ingestion/schedule_report.py` reports how the scheduled runs behaved: missing cron slots, delays, outcomes and runs that hit the `--max-minutes` budget. It reads a capture folder offline, so the report can be regenerated from recorded inputs. Make the capture from the repository root; the `measurements` branch is read with `git archive` and never checked out:

```bash
start=2026-12-04
end=2026-12-11
capture="data/schedule/$(date -u +%Y-%m-%d)"
mkdir -p "$capture/branch"
git fetch origin measurements
git rev-parse origin/measurements > "$capture/branch-commit.txt"
git archive "$(cat "$capture/branch-commit.txt")" | tar -x -C "$capture/branch"
gh api --paginate --slurp "repos/{owner}/{repo}/actions/workflows/measure-source.yml/runs?per_page=100&created=$start..$end" > "$capture/runs.json"
date -u +%Y-%m-%dT%H:%M:%SZ > "$capture/captured-at.txt"
uv run python -m ingestion.schedule_report --capture-dir "$capture" --start "$start" --end "$end" --output "$capture/report.json"
```

The report range ends before `end`, but the `created` filter includes the day `end`, one day past the range, so a run for the last slot that GitHub creates after midnight is still included. If the runs in `runs.json` do not add up to `total_count`, the report exits with code 1.

### Reduce the schedule

If the load on the public API should be reduced, for example after the observation window ends on 2027-01-31, change the cron in `.github/workflows/measure-source.yml` from `17 */3 * * *` to a longer interval such as `17 */4 * * *` in a pull request. Existing files stay valid, and the analysis uses `started_at`, not the schedule.

### Stop the measurement

Disabling takes effect immediately and can be reversed with `gh workflow enable measure-source.yml`:

```bash
gh workflow disable measure-source.yml
```

To stop for good, remove the workflow (or its `schedule` trigger) in a pull request. The `measurements` branch and its data stay.

## Appendix: README of the `measurements` branch

```markdown
# measurements

Data only. This branch holds the automated measurements of the NYC 311 source on NYC Open Data
(datasets `erm2-nwe9` and `76ig-c548`), written every three hours by the GitHub Actions
workflow `measure-source` on `main`. There is no code here.

- Layout: `<dataset>/<YYYY>/<MM>/<run start as YYYY-MM-DDTHHMMSSZ>.json`, one file per dataset
  and run, one commit per run.
- Format: JSON, `schema_version` 1. On the `main` branch, the fields are defined in the module
  docstring of `ingestion/measure_source.py`, and the methodology is in
  `docs/source-measurements.md`.
- Commits are made by `github-actions[bot]` and are unsigned. Only this initial commit is signed.
- The workflow never changes a published file. Do not edit or rebase this branch by hand.
- Read it without checking it out in the main working tree, for example with
  `git archive origin/measurements | tar -x -C <dir>`.
```
