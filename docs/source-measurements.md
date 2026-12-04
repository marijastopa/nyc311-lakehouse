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
