"""Measure the NYC 311 source: freshness, row count and recent batch profile, repeated.

Usage: uv run python -m ingestion.measure_source --out-dir data/measurements/auto

The SODA3 API is served by backend copies that are not always consistent: a copy can lag a
daily batch for hours, count(*) answers flap, and an answer can be empty with HTTP 200.
Every measurement is therefore repeated, and every answer is stored as returned, together
with allowlisted response headers (for example which copy answered). This script does not
interpret anything; the analysis reads the files later (docs/source-measurements.md).

Per dataset, three sections are sampled in this order (default sample counts in brackets):
  freshness  SELECT max(:updated_at)                         (--freshness-samples, 10)
  count      SELECT count(*)                                 (--count-samples, 2)
  batches    rows per :updated_at within --lookback-hours    (--batch-samples, 10)

The sample counts are fixed. The script never uses the response headers to decide how many
samples to take, so every run has the same design. The batch profile gets 10 samples because
a lagging copy returns an empty list for it and, on 2026-12-02, roughly half the requests hit
such a copy: 3 samples would all miss the current copy in about 1 run in 8, 10 samples in
about 1 run in 1,000. A batch sample took about 0.5 s on 2026-12-02. The count gets only 2
samples: a full count(*) on erm2-nwe9 took 5-128 s and about 80% of the run time on
2026-12-02, the total row count changes slowly, 2 samples in each of 8 runs a day still give
many counts per day from each copy, and fewer full counts mean less load on the public API.

Cache bypass: identical query text is answered from a per-copy cache, so every sample uses
column aliases unique to the run and the sample, for example m_20261202t181700z_3.

Output: one JSON file per dataset and run, written via a temporary file and an atomic rename:
  <out-dir>/<dataset>/<YYYY>/<MM>/<run start as YYYY-MM-DDTHHMMSSZ>.json
Schema version 1. Top-level fields:
  schema_version, dataset_id
  revision        free text from --revision (the workflow passes the commit SHA), or null
  started_at      run start (UTC), shared by all files of the run and used in the file name
  finished_at     when this dataset's samples were done
  lookback_since  lower bound of the batch profile window
  settings        every parameter that shapes the run: freshness_samples, count_samples,
                  batch_samples, lookback_hours, max_minutes, batch_page_size; each file is
                  self-describing, so runs with different settings cannot be mixed up
  freshness, count, batches
Each section holds one ordered list of samples. Every sample has
  sample (1-based), started_at (UTC), elapsed_ms, query, meta (allowlisted response headers)
followed by exactly one of
  value, empty        freshness and count; empty is true when HTTP 200 returned no row
  truncated, batches  batch profile; truncated is true when the page was full
  error               one line; the run continues with the next sample
Values are stored as the API returned them, except counts, which are parsed to int.
elapsed_ms comes from a monotonic clock and includes the client's own retries. A sample
skipped because the --max-minutes budget ran out has elapsed_ms null, empty meta, an error
starting with "skipped", and started_at set to when it was skipped.

Exit codes:
  0  Every file was written and every section of every dataset has at least one answer.
  1  A file could not be written, or a section has no answer at all. Every file that could
     be written is kept.
  2  Usage or configuration error: invalid arguments (argparse exits with 2) or a missing
     app token.
"""

import argparse
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import httpx

from ingestion.errors import describe_error
from ingestion.soda import (
    MissingAppTokenError,
    Row,
    SodaClient,
    UnexpectedResponseError,
    response_metadata,
)

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DEFAULT_DATASETS = ("erm2-nwe9", "76ig-c548")
DEFAULT_FRESHNESS_SAMPLES = 10
DEFAULT_COUNT_SAMPLES = 2
DEFAULT_BATCH_SAMPLES = 10
DEFAULT_LOOKBACK_HOURS = 30
DEFAULT_MAX_MINUTES = 10
BATCH_PAGE_SIZE = 10_000
SECTIONS = ("freshness", "count", "batches")

# Dataset IDs end up in file paths, so only the Socrata form (four-four) is accepted.
DATASET_ID_PATTERN = re.compile(r"[a-z0-9]{4}-[a-z0-9]{4}")
NON_NEGATIVE_INTEGER = re.compile(r"[0-9]+")

Clock = Callable[[], datetime]
Monotonic = Callable[[], float]
Sample = dict[str, Any]
Record = dict[str, Any]


@dataclass(frozen=True)
class Settings:
    freshness_samples: int = DEFAULT_FRESHNESS_SAMPLES
    count_samples: int = DEFAULT_COUNT_SAMPLES
    batch_samples: int = DEFAULT_BATCH_SAMPLES
    lookback_hours: int = DEFAULT_LOOKBACK_HOURS
    max_minutes: int = DEFAULT_MAX_MINUTES
    batch_page_size: int = BATCH_PAGE_SIZE


@dataclass(frozen=True)
class PlannedSample:
    section: str
    number: int
    query: str
    page_size: int
    parse: Callable[[list[Row]], Sample]


def utc_now() -> datetime:
    return datetime.now(UTC)


def format_timestamp(moment: datetime) -> str:
    """ISO 8601 in UTC with milliseconds and a Z suffix, for example 2026-12-02T18:17:00.123Z."""
    if moment.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    utc = moment.astimezone(UTC)
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def run_tag(run_start: datetime) -> str:
    """Run identifier for column aliases (a valid SoQL identifier part): 20261202t181700z."""
    return f"{run_start.astimezone(UTC):%Y%m%dt%H%M%Sz}"


def output_path(out_dir: Path, dataset_id: str, run_start: datetime) -> Path:
    utc = run_start.astimezone(UTC)
    return out_dir / dataset_id / f"{utc:%Y}" / f"{utc:%m}" / f"{utc:%Y-%m-%dT%H%M%SZ}.json"


def parse_count(value: Any, what: str) -> int:
    """A count as returned by the API (a string of digits) parsed to int."""
    if isinstance(value, str) and NON_NEGATIVE_INTEGER.fullmatch(value):
        return int(value)
    raise UnexpectedResponseError(f"{what} is not a non-negative integer: {value!r}")


def single_value(rows: list[Row], alias: str) -> Sample:
    """value and empty for a one-row aggregate. A missing key means null, as everywhere in SODA."""
    if not rows:
        return {"value": None, "empty": True}
    return {"value": rows[0].get(alias), "empty": False}


def count_value(rows: list[Row], alias: str) -> Sample:
    outcome = single_value(rows, alias)
    if outcome["value"] is not None:
        outcome["value"] = parse_count(outcome["value"], alias)
    return outcome


def batch_profile(rows: list[Row], time_alias: str, rows_alias: str, page_size: int) -> Sample:
    """One entry per :updated_at value. A full page may be incomplete, so it is flagged."""
    batches = []
    for number, row in enumerate(rows, start=1):
        if time_alias not in row:
            raise UnexpectedResponseError(f"Batch row {number} has no {time_alias}")
        rows_in_batch = parse_count(row.get(rows_alias), f"{rows_alias} in batch row {number}")
        batches.append({"updated_at": row[time_alias], "rows": rows_in_batch})
    return {"truncated": len(rows) >= page_size, "batches": batches}


def plan_samples(tag: str, lookback_since: str, settings: Settings) -> list[PlannedSample]:
    """All samples of one dataset in execution order, each with its own column aliases."""
    planned = []
    for n in range(1, settings.freshness_samples + 1):
        alias = f"m_{tag}_{n}"
        query = f"SELECT max(:updated_at) AS {alias}"
        planned.append(PlannedSample("freshness", n, query, 1, partial(single_value, alias=alias)))
    for n in range(1, settings.count_samples + 1):
        alias = f"c_{tag}_{n}"
        query = f"SELECT count(*) AS {alias}"
        planned.append(PlannedSample("count", n, query, 1, partial(count_value, alias=alias)))
    for n in range(1, settings.batch_samples + 1):
        time_alias, rows_alias = f"t_{tag}_{n}", f"n_{tag}_{n}"
        # Verified form: the aliases only in SELECT, GROUP BY and ORDER BY repeat :updated_at.
        query = (
            f"SELECT :updated_at AS {time_alias}, count(*) AS {rows_alias} "
            f"WHERE :updated_at > '{lookback_since}' "
            "GROUP BY :updated_at ORDER BY :updated_at"
        )
        parse = partial(
            batch_profile,
            time_alias=time_alias,
            rows_alias=rows_alias,
            page_size=settings.batch_page_size,
        )
        planned.append(PlannedSample("batches", n, query, settings.batch_page_size, parse))
    return planned


def take_sample(
    client: SodaClient,
    dataset_id: str,
    planned: PlannedSample,
    clock: Clock,
    monotonic: Monotonic,
    deadline: float,
    max_minutes: int,
) -> Sample:
    """Run one planned query and describe the outcome. Expected errors become an error field."""
    head: Sample = {"sample": planned.number, "started_at": format_timestamp(clock())}
    if monotonic() >= deadline:
        return {
            **head,
            "elapsed_ms": None,
            "query": planned.query,
            "meta": {},
            "error": f"skipped: run time budget of {max_minutes} min exhausted",
        }

    start = monotonic()
    meta: dict[str, str] = {}
    try:
        result = client.query_with_metadata(
            dataset_id, planned.query, page_number=1, page_size=planned.page_size
        )
        meta = result.metadata
        outcome = planned.parse(result.rows)
    except httpx.HTTPStatusError as exc:  # includes RetryAfterTooLongError
        meta = response_metadata(exc.response)
        outcome = {"error": describe_error(exc)}
    except httpx.HTTPError as exc:  # network errors: no response, so no metadata
        outcome = {"error": describe_error(exc)}
    except UnexpectedResponseError as exc:
        meta = exc.metadata or meta
        outcome = {"error": describe_error(exc)}
    elapsed_ms = round((monotonic() - start) * 1000)
    return {**head, "elapsed_ms": elapsed_ms, "query": planned.query, "meta": meta, **outcome}


def measure_dataset(
    client: SodaClient,
    dataset_id: str,
    run_start: datetime,
    settings: Settings,
    clock: Clock,
    monotonic: Monotonic,
    deadline: float,
    revision: str | None = None,
) -> Record:
    """Take every planned sample of one dataset and return the record to be written."""
    lookback_since = format_timestamp(run_start - timedelta(hours=settings.lookback_hours))
    record: Record = {
        "schema_version": SCHEMA_VERSION,
        "dataset_id": dataset_id,
        "revision": revision,
        "started_at": format_timestamp(run_start),
        "finished_at": None,
        "lookback_since": lookback_since,
        "settings": asdict(settings),
        **{section: {"samples": []} for section in SECTIONS},
    }
    for planned in plan_samples(run_tag(run_start), lookback_since, settings):
        sample = take_sample(
            client, dataset_id, planned, clock, monotonic, deadline, settings.max_minutes
        )
        if "error" in sample:
            logger.warning(
                "%s %s sample %d: %s", dataset_id, planned.section, planned.number, sample["error"]
            )
        record[planned.section]["samples"].append(sample)
    record["finished_at"] = format_timestamp(clock())
    return record


def sections_without_answers(record: Record) -> list[str]:
    return [
        section
        for section in SECTIONS
        if all("error" in sample for sample in record[section]["samples"])
    ]


def discard(path: Path) -> None:
    """Delete a temporary file while another error is handled; never hide that error."""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not delete %s: %s", path, describe_error(exc))


def write_record(record: Record, path: Path) -> None:
    """Write the record as JSON via a temporary file in the same directory and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(temp, path)
    except BaseException:
        discard(temp)
        raise


def dataset_id_arg(value: str) -> str:
    if not DATASET_ID_PATTERN.fullmatch(value):
        raise argparse.ArgumentTypeError(f"invalid dataset ID {value!r}, expected abcd-1234")
    return value


def positive_int(value: str) -> int:
    number = int(value)  # argparse turns a ValueError into a usage error
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {number}")
    return number


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Measure freshness, row count and recent batches of NYC 311 datasets."
    )
    parser.add_argument(
        "--dataset",
        dest="datasets",
        action="append",
        type=dataset_id_arg,
        default=None,
        help=f"SODA dataset ID, repeatable (default: {' and '.join(DEFAULT_DATASETS)})",
    )
    parser.add_argument("--out-dir", type=Path, required=True, help="root output directory")
    parser.add_argument("--freshness-samples", type=positive_int, default=DEFAULT_FRESHNESS_SAMPLES)
    parser.add_argument("--count-samples", type=positive_int, default=DEFAULT_COUNT_SAMPLES)
    parser.add_argument("--batch-samples", type=positive_int, default=DEFAULT_BATCH_SAMPLES)
    parser.add_argument(
        "--lookback-hours",
        type=positive_int,
        default=DEFAULT_LOOKBACK_HOURS,
        help="batch profile window before the run start",
    )
    parser.add_argument(
        "--max-minutes",
        type=positive_int,
        default=DEFAULT_MAX_MINUTES,
        help="run time budget; samples not started in time are recorded as skipped",
    )
    parser.add_argument(
        "--revision",
        default=None,
        help="free text stored as provenance, for example the commit SHA (default: null)",
    )
    args = parser.parse_args(argv)
    if args.datasets is None:
        args.datasets = list(DEFAULT_DATASETS)
    if len(set(args.datasets)) != len(args.datasets):
        parser.error("each --dataset may be given only once")
    return args


def main(
    argv: Sequence[str] | None = None,
    client_factory: Callable[[], SodaClient] = SodaClient,
    clock: Clock = utc_now,
    monotonic: Monotonic = time.monotonic,
) -> int:
    """Parse arguments, measure every dataset and write one file each. Returns the exit code."""
    args = parse_args(argv)
    settings = Settings(
        freshness_samples=args.freshness_samples,
        count_samples=args.count_samples,
        batch_samples=args.batch_samples,
        lookback_hours=args.lookback_hours,
        max_minutes=args.max_minutes,
    )

    try:
        client = client_factory()
    except MissingAppTokenError as exc:
        logger.error("%s", exc)
        return 2

    run_start = clock()
    if run_start.tzinfo is None:
        raise ValueError("clock must return timezone-aware datetimes")
    deadline = monotonic() + settings.max_minutes * 60
    exit_code = 0
    with client:
        for dataset_id in args.datasets:
            record = measure_dataset(
                client,
                dataset_id,
                run_start,
                settings,
                clock,
                monotonic,
                deadline,
                revision=args.revision,
            )
            for section in SECTIONS:
                samples = record[section]["samples"]
                errors = sum("error" in sample for sample in samples)
                logger.info(
                    "%s %s: %d answers, %d errors",
                    dataset_id,
                    section,
                    len(samples) - errors,
                    errors,
                )
            missing = sections_without_answers(record)
            if missing:
                logger.error("%s: no answer at all in %s", dataset_id, ", ".join(missing))
                exit_code = 1

            path = output_path(args.out_dir, dataset_id, run_start)
            try:
                write_record(record, path)
            except OSError as exc:
                logger.error("Could not write %s: %s", path, describe_error(exc))
                exit_code = 1
                continue
            logger.info("Wrote %s", path)
    return exit_code


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    raise SystemExit(main())
