"""Download a date range of NYC 311 service requests to a JSON Lines file.

Usage: uv run python -m ingestion.download_sample [--start 2026-01-01] [--end 2026-02-01]

Without --out, the file is data/sample/{dataset}_{start}_{end}.jsonl, for example
data/sample/erm2-nwe9_2026-01-01_2026-02-01.jsonl.

The file is written as <out>.part and renamed to <out> only after verification:
the row count matches a count(*) query with the same filter, and every unique_key is unique.
An existing <out> is replaced only by a verified download.

Exit codes:
  0  The download was written, verified and renamed to <out>. This includes an empty result,
     which is logged as a warning.
  1  The download failed or could not be verified. A failed download deletes <out>.part;
     if that deletion itself fails, a warning is logged.
     If <out>.part exists afterwards, it holds a complete download that was not verified
     (count mismatch, duplicate keys, or a failed count(*) query) and is kept for inspection.
  2  Usage or configuration error: invalid arguments (argparse exits with 2) or a missing
     app token.

An interruption (Ctrl-C) while pages are fetched deletes <out>.part. An interruption during
the count(*) query keeps it, because all pages were already written.
"""

import argparse
import json
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TextIO

import httpx

from ingestion.soda import MissingAppTokenError, Row, SodaClient, UnexpectedResponseError

logger = logging.getLogger(__name__)

DEFAULT_DATASET = "erm2-nwe9"
DEFAULT_START = date(2026, 1, 1)
DEFAULT_END = date(2026, 2, 1)
DEFAULT_PAGE_SIZE = 10_000
SAMPLE_DIR = Path("data/sample")


class MissingUniqueKeyError(ValueError):
    """A row returned by the API has no unique_key."""


# Expected failures get one log line and exit code 1. Anything else is a bug and propagates
# with its traceback.
DOWNLOAD_ERRORS = (httpx.HTTPError, UnexpectedResponseError, MissingUniqueKeyError, OSError)
VERIFY_ERRORS = (httpx.HTTPError, UnexpectedResponseError)


@dataclass(frozen=True)
class WriteStats:
    rows: int
    duplicated_keys: int


def created_date_filter(start: date, end: date) -> str:
    """SoQL filter for start <= created_date < end.

    created_date is a floating timestamp (no time zone), so the bounds have none either.
    Both values are date objects, so no free text reaches the query.
    """
    return (
        f"created_date >= '{start.isoformat()}T00:00:00' "
        f"AND created_date < '{end.isoformat()}T00:00:00'"
    )


def default_out_path(dataset_id: str, start: date, end: date) -> Path:
    """Output path derived from the arguments, so different ranges never overwrite each other."""
    return SAMPLE_DIR / f"{dataset_id}_{start.isoformat()}_{end.isoformat()}.jsonl"


def describe_error(exc: BaseException) -> str:
    """Error type and the first line of its message, so each error is logged on one line.

    httpx status errors, for example, add a second line with a documentation link.
    """
    lines = str(exc).splitlines()
    return f"{type(exc).__name__}: {lines[0]}" if lines else type(exc).__name__


def discard_part(part: Path) -> None:
    """Delete an unfinished <out>.part file.

    Called while another error is being handled, so a failure here is logged as a warning
    instead of raised: the original error must be the one that is reported or re-raised.
    """
    try:
        part.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not delete %s: %s", part, describe_error(exc))


def write_rows(pages: Iterable[list[Row]], out: TextIO) -> WriteStats:
    """Write rows as JSON Lines and count unique_key values that occur more than once.

    Raises MissingUniqueKeyError, naming the row (1-based, in API order), for a row without
    unique_key.
    """
    seen: set[str] = set()
    duplicated: set[str] = set()
    rows = 0
    for page_number, page in enumerate(pages, start=1):
        for row in page:
            if rows == 0 and ":updated_at" not in row:
                logger.warning("The first row has no :updated_at system field")
            if "unique_key" not in row:
                raise MissingUniqueKeyError(
                    f"Row {rows + 1} (page {page_number}) has no unique_key"
                )
            key = row["unique_key"]
            if key in seen:
                duplicated.add(key)
            else:
                seen.add(key)
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            rows += 1
        logger.info("Fetched %d rows so far", rows)
    return WriteStats(rows=rows, duplicated_keys=len(duplicated))


def fetch_count(client: SodaClient, dataset_id: str, where: str) -> int:
    soql = f"SELECT count(*) AS row_count WHERE {where}"
    rows = client.query(dataset_id, soql, page_number=1, page_size=1)
    try:
        return int(rows[0]["row_count"])
    except (IndexError, KeyError, ValueError) as exc:
        raise UnexpectedResponseError(f"Unexpected count(*) response: {rows!r}") from exc


def download(
    client: SodaClient,
    dataset_id: str,
    start: date,
    end: date,
    page_size: int,
    out: Path,
) -> int:
    """Download, verify and rename to out; return the exit code (see the module docstring).

    The caller owns the client and closes it.
    """
    part = out.with_name(out.name + ".part")
    where = created_date_filter(start, end)
    select_soql = f"SELECT * WHERE {where} ORDER BY unique_key"

    # Before the guarded block: if the directory cannot be created, no <out>.part exists yet,
    # so there is nothing to clean up.
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.error("Download failed: %s", describe_error(exc))
        return 1

    logger.info("Downloading %s, created_date in [%s, %s), to %s", dataset_id, start, end, part)
    try:
        with part.open("w", encoding="utf-8") as f:
            stats = write_rows(client.iter_pages(dataset_id, select_soql, page_size), f)
    except DOWNLOAD_ERRORS as exc:
        logger.error("Download failed: %s", describe_error(exc))
        discard_part(part)
        return 1
    except BaseException:
        # Interruptions and unexpected errors must not leave a partial file behind either.
        discard_part(part)
        raise

    if stats.rows == 0:
        logger.warning("No rows matched the filter; check the dataset ID and dates")

    # From here on <out>.part is complete, so it is kept if anything goes wrong, including
    # an interruption.
    try:
        expected = fetch_count(client, dataset_id, where)
    except VERIFY_ERRORS as exc:
        logger.error(
            "Download could not be verified: count(*) failed: %s. Keeping %s for inspection",
            describe_error(exc),
            part,
        )
        return 1

    logger.info("Rows written: %d; rows reported by count(*): %d", stats.rows, expected)
    verified = True
    if stats.rows != expected:
        logger.error("Row count mismatch: wrote %d, expected %d", stats.rows, expected)
        verified = False
    if stats.duplicated_keys:
        logger.error("%d unique_key values occur more than once", stats.duplicated_keys)
        verified = False
    if not verified:
        logger.error("Download not verified; keeping %s for inspection", part)
        return 1

    logger.info("Verified: %d rows, matching count(*), 0 duplicate keys", stats.rows)
    part.replace(out)
    logger.info("Wrote %s", out)
    return 0


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download NYC 311 service requests for a date range to JSON Lines."
    )
    parser.add_argument("--dataset", default=DEFAULT_DATASET, help="SODA dataset ID")
    parser.add_argument(
        "--start",
        type=date.fromisoformat,
        default=DEFAULT_START,
        help="first created_date day, inclusive (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=DEFAULT_END,
        help="last created_date day, exclusive (YYYY-MM-DD)",
    )
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE, help="rows per page")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="output .jsonl file (default: data/sample/{dataset}_{start}_{end}.jsonl)",
    )
    args = parser.parse_args(argv)
    if args.start >= args.end:
        parser.error("--start must be earlier than --end")
    if args.page_size < 1:
        parser.error("--page-size must be at least 1")
    return args


def main(
    argv: Sequence[str] | None = None,
    client_factory: Callable[[], SodaClient] = SodaClient,
) -> int:
    """Parse arguments, create the client and run the download. Returns the exit code."""
    args = parse_args(argv)
    out: Path = args.out or default_out_path(args.dataset, args.start, args.end)

    try:
        client = client_factory()
    except MissingAppTokenError as exc:
        logger.error("%s", exc)
        return 2

    with client:
        return download(client, args.dataset, args.start, args.end, args.page_size, out)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    raise SystemExit(main())
