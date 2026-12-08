"""Measure the update batches of NYC 311 for whole UTC days of :updated_at (#9).

Usage:
  uv run python -m ingestion.measure_updates --start 2026-12-01 --end 2026-12-02 \
      --output data/measurements/updates/2026-12-01_2026-12-02.json [--overwrite]

Read-only. For every UTC day D from --start to --end (inclusive), all rows whose :updated_at
falls in D are measured with server-side aggregation (no rows are downloaded):
  Q1  total rows                  count(*)
  Q2  batches                     count(*) grouped by the exact :updated_at value
  Q3  new rows per batch          Q2, limited to :created_at in D
  Q4  age of all changed rows     one count(*) per age bucket of created_date
  Q5  oldest created_date         min(created_date)
  Q6  age of the new rows         Q4, limited to :created_at in D
  Q7  oldest new created_date     Q5, limited to :created_at in D
Age buckets, in days between D and the date of created_date: 0, 1, 2, 3-7, 8-30, 31-60,
61-365 and more than 365. A batch is one exact :updated_at value, as in
ingestion/measure_source.py: SoQL date functions do not apply to the system fields, so nothing
is truncated. "Earlier" rows in a batch are Q2 minus Q3. Rows without created_date are Q1
minus the sum of the Q4 buckets (for new rows: Q3 minus the sum of the Q6 buckets).

Why Q6 and Q7: a row that is new by the system field (:created_at in D) can be a request
created shortly before D, because publication lags, or an old request that was deleted and
inserted again. Observed on 2026-12-01 (docs/data-dictionary.md), the newest created_date was
about two days behind the publication; whether that lag holds is to be verified with these
measurements. A single threshold cannot separate lag from re-inserted old records, so the new
rows get the same age distribution as all changed rows, and their oldest created_date.

Backend copies: the API is served by copies that can lag a daily batch. Every answer is
checked with soda.out_of_date_state(); an answer that is stale or unknown (header missing or
unreadable) is rejected and the query is repeated with a new column alias, which bypasses the
per-copy query cache, up to --max-attempts times. An HTTP 400 that says no copy can serve the
query (soda.NO_SECONDARY_ERROR_CODES) is rejected and repeated the same way; any other HTTP
error ends the query. Rejected answers are kept in the output.

Limitations:
  - :updated_at keeps only the last change of a row, so a past day shows only the rows that
    were not touched again since. The meaningful measurement is the latest publication; older
    days give lower bounds.
  - A day that is not over at the start of the run (today, UTC) is recorded with
    day_complete false.
  - "New" means :created_at in the same UTC day. The age compares the UTC day D with
    created_date, which is New York local time, so a boundary case can shift by one day.
  - The queries run one after another and may be answered by different current copies, so
    the sums are checked instead of assumed (see "checks").
  - A failed query (an HTTP error, no current answer, or an unexpected answer) is recorded as
    an error for that query; the other metrics of the day are still computed and written.

Output: a table on stdout and one JSON file (--output), written atomically. Schema version 2:
  schema_version, dataset_id, revision, started_at, finished_at, start, end, settings, days
Each day has day, day_complete, window, total_rows, batch_count, batch_size_classes,
batch_size_stats, batches (updated_at, rows, new_rows, earlier_rows), new_rows, earlier_rows,
age_buckets, missing_created_date, oldest_created_date, new_age_buckets,
new_missing_created_date, oldest_new_created_date, checks and queries (name, query, attempts,
elapsed_seconds, meta, rejected, and error if the query failed). Each rejected entry has
attempt, state (stale, unknown or no_secondary) and meta. elapsed_seconds comes from a
monotonic clock and covers all attempts of the query, including the client's own retries.
Values that could not be measured are null. In version 1, an HTTP 400 with one of the no-copy
codes ended the query with an error instead of being rejected and repeated; all measure_updates
files cited in ADR 0012 are version 1.

Exit codes:
  0  The file was written, no query failed and every check passed.
  1  The file was written, but a query failed or a check did not pass; or the file could not
     be written (also when --output was created during the run).
  2  Usage or configuration error: invalid arguments (argparse exits with 2), --end after
     today (UTC), an existing --output without --overwrite, or a missing app token.
"""

import argparse
import logging
import os
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx

from ingestion.ages import AGE_BUCKETS
from ingestion.cli import dataset_id_arg, positive_int
from ingestion.errors import describe_error
from ingestion.output import aligned, write_record
from ingestion.soda import (
    MissingAppTokenError,
    Row,
    SodaClient,
    UnexpectedResponseError,
    api_error_code,
    format_timestamp,
    is_no_secondary_error,
    out_of_date_state,
    parse_count,
    response_metadata,
    run_tag,
)

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2
DEFAULT_DATASET = "erm2-nwe9"
DEFAULT_MAX_ATTEMPTS = 10
BATCH_PAGE_SIZE = 10_000

# (label, minimum rows, maximum rows or None for no limit)
SIZE_CLASSES: tuple[tuple[str, int, int | None], ...] = (
    ("1", 1, 1),
    ("2-10", 2, 10),
    ("11-100", 11, 100),
    ("101-1000", 101, 1_000),
    ("1001-10000", 1_001, 10_000),
    ("10001-100000", 10_001, 100_000),
    (">100000", 100_001, None),
)

Clock = Callable[[], datetime]
Monotonic = Callable[[], float]
Record = dict[str, Any]
QueryLog = dict[str, Any]
RejectedState = Literal["stale", "unknown", "no_secondary"]
# Builds the query for one attempt: alias suffix in, (SoQL, aliases by role) out.
Builder = Callable[[str], tuple[str, dict[str, str]]]


@dataclass(frozen=True)
class Settings:
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    batch_page_size: int = BATCH_PAGE_SIZE


def utc_now() -> datetime:
    return datetime.now(UTC)


def day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def system_day_condition(field: str, day: date) -> str:
    """A system field (fixed timestamp, UTC) within the UTC day: start inclusive, end exclusive."""
    start = format_timestamp(day_start(day))
    end = format_timestamp(day_start(day + timedelta(days=1)))
    return f"{field} >= '{start}' AND {field} < '{end}'"


def floating_date(day: date) -> str:
    """A floating timestamp literal at midnight, as in download_sample.created_date_filter."""
    return f"'{day.isoformat()}T00:00:00'"


def age_bucket_conditions(day: date) -> list[tuple[str, str]]:
    """created_date condition per age bucket. Age = D minus the date of created_date, in days."""
    conditions = []
    for label, min_age, max_age in AGE_BUCKETS:
        parts = []
        if max_age is not None:
            parts.append(f"created_date >= {floating_date(day - timedelta(days=max_age))}")
        if min_age > 0:
            parts.append(f"created_date < {floating_date(day - timedelta(days=min_age - 1))}")
        conditions.append((label, " AND ".join(parts)))
    return conditions


def size_classes(sizes: Sequence[int]) -> dict[str, int]:
    """Number of batches per size class."""
    counts = {label: 0 for label, _, _ in SIZE_CLASSES}
    for size in sizes:
        for label, low, high in SIZE_CLASSES:
            if size >= low and (high is None or size <= high):
                counts[label] += 1
                break
    return counts


def size_stats(sizes: Sequence[int]) -> dict[str, float | int | None]:
    if not sizes:
        return {"min": None, "median": None, "max": None}
    return {"min": min(sizes), "median": statistics.median(sizes), "max": max(sizes)}


def query_current(
    client: SodaClient,
    dataset_id: str,
    name: str,
    build: Builder,
    page_size: int,
    max_attempts: int,
    monotonic: Monotonic,
) -> tuple[QueryLog, list[Row] | None, dict[str, str]]:
    """Run one logical query until a backend copy that is current for the dataset answers.

    Stale and unknown answers, and HTTP 400 answers with a no-copy code, are rejected (fail
    closed) and repeated with a new alias. Returns the query log, the accepted rows (None on
    failure) and the aliases of the accepted query.
    elapsed_seconds in the log covers all attempts.
    """
    start = monotonic()
    log: QueryLog = {
        "name": name,
        "query": None,
        "attempts": 0,
        "elapsed_seconds": None,
        "meta": {},
        "rejected": [],
    }
    aliases: dict[str, str] = {}

    def done(rows: list[Row] | None) -> tuple[QueryLog, list[Row] | None, dict[str, str]]:
        log["elapsed_seconds"] = round(monotonic() - start, 3)
        return log, rows, aliases

    def reject(attempt: int, state: RejectedState, meta: dict[str, str], detail: str) -> None:
        log["rejected"].append({"attempt": attempt, "state": state, "meta": meta})
        logger.warning("%s attempt %d: %s answer rejected (%s)", name, attempt, state, detail)

    for attempt in range(1, max_attempts + 1):
        soql, aliases = build(f"a{attempt}")
        log["query"] = soql
        log["attempts"] = attempt
        try:
            result = client.query_with_metadata(
                dataset_id, soql, page_number=1, page_size=page_size
            )
        except httpx.HTTPStatusError as exc:  # includes RetryAfterTooLongError
            if is_no_secondary_error(exc.response):
                code = api_error_code(exc.response)
                reject(attempt, "no_secondary", response_metadata(exc.response), f"code {code}")
                continue
            log["meta"] = response_metadata(exc.response)
            log["error"] = describe_error(exc)
            return done(None)
        except httpx.HTTPError as exc:  # network errors: no response, so no metadata
            log["error"] = describe_error(exc)
            return done(None)
        except UnexpectedResponseError as exc:
            log["meta"] = exc.metadata
            log["error"] = describe_error(exc)
            return done(None)

        state = out_of_date_state(result.metadata, dataset_id)
        if state == "current":
            log["meta"] = result.metadata
            return done(result.rows)
        copy = result.metadata.get("x-soda2-secondary", "unknown")
        reject(attempt, state, result.metadata, f"copy {copy}")

    log["error"] = f"no current answer in {max_attempts} attempts"
    return done(None)


def one_count(rows: list[Row], alias: str) -> int:
    if len(rows) != 1:
        raise UnexpectedResponseError(f"Expected one row for {alias}, got {len(rows)}")
    return parse_count(rows[0].get(alias), alias)


def one_value(rows: list[Row], alias: str) -> Any:
    """The value of a one-row aggregate; no row or a missing key means null, as in SODA."""
    return rows[0].get(alias) if rows else None


def batch_rows(rows: list[Row], time_alias: str, rows_alias: str, page_size: int) -> list[Row]:
    """One entry per :updated_at value. A full page may be incomplete, so it is an error."""
    if len(rows) >= page_size:
        raise UnexpectedResponseError(
            f"The page is full ({len(rows)} groups); groups may be missing"
        )
    batches = []
    for number, row in enumerate(rows, start=1):
        if time_alias not in row:
            raise UnexpectedResponseError(f"Batch row {number} has no {time_alias}")
        count = parse_count(row.get(rows_alias), f"{rows_alias} in batch row {number}")
        batches.append({"updated_at": row[time_alias], "rows": count})
    return batches


def measure_day(
    client: SodaClient,
    dataset_id: str,
    day: date,
    tag: str,
    settings: Settings,
    complete: bool,
    monotonic: Monotonic,
) -> Record:
    """Run Q1 to Q7 for one UTC day and derive the metrics and checks."""
    window = system_day_condition(":updated_at", day)
    created_in_day = system_day_condition(":created_at", day)
    queries: list[QueryLog] = []

    def alias(prefix: str, key: str, suffix: str) -> str:
        return f"{prefix}_{tag}_{day:%Y%m%d}_{key}_{suffix}"

    def run(name: str, build: Builder, parse: Callable[[list[Row], dict[str, str]], Any]) -> Any:
        page_size = settings.batch_page_size if name.startswith(("q2", "q3")) else 1
        log, rows, aliases = query_current(
            client, dataset_id, name, build, page_size, settings.max_attempts, monotonic
        )
        queries.append(log)
        if rows is None:
            logger.warning("%s %s: %s", day, name, log["error"])
            return None
        try:
            return parse(rows, aliases)
        except UnexpectedResponseError as exc:
            log["error"] = describe_error(exc)
            logger.warning("%s %s: %s", day, name, log["error"])
            return None

    def count_query(key: str, condition: str) -> Builder:
        def build(suffix: str) -> tuple[str, dict[str, str]]:
            n = alias("n", key, suffix)
            return f"SELECT count(*) AS {n} WHERE {condition}", {"n": n}

        return build

    def batch_query(key: str, condition: str) -> Builder:
        def build(suffix: str) -> tuple[str, dict[str, str]]:
            t, n = alias("t", key, suffix), alias("n", key, suffix)
            # Verified form: the aliases only in SELECT, GROUP BY and ORDER BY repeat :updated_at.
            soql = (
                f"SELECT :updated_at AS {t}, count(*) AS {n} WHERE {condition} "
                "GROUP BY :updated_at ORDER BY :updated_at"
            )
            return soql, {"t": t, "n": n}

        return build

    def min_query(key: str, condition: str) -> Builder:
        def build(suffix: str) -> tuple[str, dict[str, str]]:
            m = alias("m", key, suffix)
            return f"SELECT min(created_date) AS {m} WHERE {condition}", {"m": m}

        return build

    def parse_batches(rows: list[Row], aliases: dict[str, str]) -> list[Row]:
        return batch_rows(rows, aliases["t"], aliases["n"], settings.batch_page_size)

    def parse_count_rows(rows: list[Row], aliases: dict[str, str]) -> int:
        return one_count(rows, aliases["n"])

    def parse_min(rows: list[Row], aliases: dict[str, str]) -> Any:
        return one_value(rows, aliases["m"])

    def age_distribution(name: str, key: str, condition: str) -> dict[str, int | None]:
        return {
            label: run(
                f"{name}_{label}",
                count_query(f"{key}_{index}", f"{condition} AND {bucket}"),
                parse_count_rows,
            )
            for index, (label, bucket) in enumerate(age_bucket_conditions(day), start=1)
        }

    new_condition = f"{window} AND {created_in_day}"
    total = run("q1_total", count_query("q1", window), parse_count_rows)
    batches = run("q2_batches", batch_query("q2", window), parse_batches)
    new_batches = run("q3_new_per_batch", batch_query("q3", new_condition), parse_batches)
    age_buckets = age_distribution("q4_age", "q4", window)
    oldest = run("q5_oldest_created_date", min_query("q5", window), parse_min)
    new_age_buckets = age_distribution("q6_new_age", "q6", new_condition)
    oldest_new = run("q7_oldest_new_created_date", min_query("q7", new_condition), parse_min)

    new_by_batch = (
        {b["updated_at"]: b["rows"] for b in new_batches} if new_batches is not None else None
    )
    merged = None
    if batches is not None:
        merged = []
        for batch in batches:
            new = None if new_by_batch is None else new_by_batch.get(batch["updated_at"], 0)
            earlier = None if new is None else batch["rows"] - new
            merged.append({**batch, "new_rows": new, "earlier_rows": earlier})
    sizes = [b["rows"] for b in batches] if batches is not None else []
    rows_by_batch = {b["updated_at"]: b["rows"] for b in batches} if batches is not None else {}
    new_total = sum(new_by_batch.values()) if new_by_batch is not None else None
    buckets_complete = all(value is not None for value in age_buckets.values())
    bucket_sum = sum(v for v in age_buckets.values() if v is not None)
    new_buckets_complete = all(value is not None for value in new_age_buckets.values())
    new_bucket_sum = sum(v for v in new_age_buckets.values() if v is not None)

    checks: dict[str, bool | None] = {
        "batches_sum_equals_total": (
            None if total is None or batches is None else sum(sizes) == total
        ),
        "new_within_batches": (
            None
            if batches is None or new_by_batch is None
            else all(
                ts in rows_by_batch and n <= rows_by_batch[ts] for ts, n in new_by_batch.items()
            )
        ),
        "age_buckets_within_total": (
            None if total is None or not buckets_complete else bucket_sum <= total
        ),
        "new_age_buckets_within_new": (
            None if new_total is None or not new_buckets_complete else new_bucket_sum <= new_total
        ),
        "new_age_buckets_within_age_buckets": (
            None
            if not buckets_complete or not new_buckets_complete
            else all(new_age_buckets[label] <= age_buckets[label] for label in age_buckets)
        ),
    }

    return {
        "day": day.isoformat(),
        "day_complete": complete,
        "window": {
            "from": format_timestamp(day_start(day)),
            "to": format_timestamp(day_start(day + timedelta(days=1))),
        },
        "total_rows": total,
        "batch_count": None if batches is None else len(batches),
        "batch_size_classes": None if batches is None else size_classes(sizes),
        "batch_size_stats": None if batches is None else size_stats(sizes),
        "batches": merged,
        "new_rows": new_total,
        "earlier_rows": None if total is None or new_total is None else total - new_total,
        "age_buckets": age_buckets,
        "missing_created_date": (
            None if total is None or not buckets_complete else total - bucket_sum
        ),
        "oldest_created_date": oldest,
        "new_age_buckets": new_age_buckets,
        "new_missing_created_date": (
            None if new_total is None or not new_buckets_complete else new_total - new_bucket_sum
        ),
        "oldest_new_created_date": oldest_new,
        "checks": checks,
        "queries": queries,
    }


def day_ok(day: Record) -> bool:
    return all("error" not in q for q in day["queries"]) and all(
        value is True for value in day["checks"].values()
    )


def cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def format_table(record: Record) -> str:
    """A summary line per day, then per day the age distributions and the batches."""
    summary = [
        [
            "day",
            "complete",
            "rows",
            "batches",
            "largest",
            "new",
            "earlier",
            "oldest_created_date",
            "oldest_new_created_date",
            "ok",
        ]
    ]
    for day in record["days"]:
        stats = day["batch_size_stats"] or {}
        summary.append(
            [
                day["day"],
                cell(day["day_complete"]),
                cell(day["total_rows"]),
                cell(day["batch_count"]),
                cell(stats.get("max")),
                cell(day["new_rows"]),
                cell(day["earlier_rows"]),
                cell(day["oldest_created_date"]),
                cell(day["oldest_new_created_date"]),
                cell(day_ok(day)),
            ]
        )
    lines = aligned(summary)

    for day in record["days"]:
        lines += ["", f"{day['day']} age by created_date:"]
        ages = [["age", "all", "new"]]
        for label, _, _ in AGE_BUCKETS:
            ages.append(
                [label, cell(day["age_buckets"][label]), cell(day["new_age_buckets"][label])]
            )
        ages.append(
            [
                "no created_date",
                cell(day["missing_created_date"]),
                cell(day["new_missing_created_date"]),
            ]
        )
        lines += aligned(ages, indent="  ")

        lines += ["", f"{day['day']} batches:"]
        if day["batches"] is None:
            lines.append("  (not measured)")
            continue
        batches = [["updated_at", "rows", "new", "earlier"]]
        for batch in day["batches"]:
            batches.append(
                [
                    batch["updated_at"],
                    cell(batch["rows"]),
                    cell(batch["new_rows"]),
                    cell(batch["earlier_rows"]),
                ]
            )
        lines += aligned(batches, indent="  ")
    return "\n".join(lines)


def parse_args(argv: Sequence[str] | None, today: date) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Measure the update batches of NYC 311 per UTC day of :updated_at."
    )
    parser.add_argument(
        "--start", type=date.fromisoformat, required=True, help="first UTC day (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--end", type=date.fromisoformat, required=True, help="last UTC day, inclusive"
    )
    parser.add_argument("--output", type=Path, required=True, help="JSON output file")
    parser.add_argument("--dataset", type=dataset_id_arg, default=DEFAULT_DATASET)
    parser.add_argument(
        "--max-attempts",
        type=positive_int,
        default=DEFAULT_MAX_ATTEMPTS,
        help="attempts per query until a current backend copy answers",
    )
    parser.add_argument(
        "--revision",
        default=None,
        help="free text stored as provenance, for example the commit SHA (default: null)",
    )
    parser.add_argument(
        "--overwrite", action="store_true", help="replace an existing --output file"
    )
    args = parser.parse_args(argv)
    if args.start > args.end:
        parser.error("--start must not be after --end")
    if args.end > today:
        parser.error(f"--end must not be after today (UTC, {today.isoformat()})")
    return args


def main(
    argv: Sequence[str] | None = None,
    client_factory: Callable[[], SodaClient] = SodaClient,
    clock: Clock = utc_now,
    monotonic: Monotonic = time.monotonic,
) -> int:
    """Parse arguments, measure every day, print the table and write the JSON file."""
    run_start = clock()
    if run_start.tzinfo is None:
        raise ValueError("clock must return timezone-aware datetimes")
    today = run_start.astimezone(UTC).date()
    args = parse_args(argv, today)
    settings = Settings(max_attempts=args.max_attempts)
    if not args.overwrite and os.path.lexists(args.output):
        logger.error("%s exists; use --overwrite to replace it", args.output)
        return 2

    try:
        client = client_factory()
    except MissingAppTokenError as exc:
        logger.error("%s", exc)
        return 2

    record: Record = {
        "schema_version": SCHEMA_VERSION,
        "dataset_id": args.dataset,
        "revision": args.revision,
        "started_at": format_timestamp(run_start),
        "finished_at": None,
        "start": args.start.isoformat(),
        "end": args.end.isoformat(),
        "settings": asdict(settings),
        "days": [],
    }
    tag = run_tag(run_start)
    with client:
        day = args.start
        while day <= args.end:
            logger.info("Measuring %s %s", args.dataset, day)
            day_record = measure_day(
                client, args.dataset, day, tag, settings, day < today, monotonic
            )
            record["days"].append(day_record)
            day += timedelta(days=1)
    record["finished_at"] = format_timestamp(clock())

    print(format_table(record))

    exit_code = 0 if all(day_ok(day) for day in record["days"]) else 1
    try:
        write_record(record, args.output, overwrite=args.overwrite)
    except OSError as exc:
        logger.error("Could not write %s: %s", args.output, describe_error(exc))
        return 1
    logger.info("Wrote %s", args.output)
    return exit_code


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    raise SystemExit(main())
