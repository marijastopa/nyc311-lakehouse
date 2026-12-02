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
