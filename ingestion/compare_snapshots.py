"""Compare two local JSONL snapshots of NYC 311 rows: how old are the really changed rows? (#9)

Usage:
  uv run python -m ingestion.compare_snapshots --before BEFORE.jsonl --after AFTER.jsonl \
      --output data/compare/NAME.json [--ignore-field intersection_street_1 ...] [--overwrite]

Local and read-only: no API, no token. BEFORE is an earlier snapshot, AFTER holds the same
rows downloaded again after a publication (for example everything with :updated_at after the
snapshot). Rows are matched on unique_key.

For every AFTER row whose key is also in BEFORE, the non-system fields are compared (the
system fields :id, :version, :created_at and :updated_at change on every touch and are never
compared). SODA leaves null fields out of a row, so a missing field means null: a field that
goes from a value to missing, or from missing to a value, is a change. A row counts as
changed when at least one field that is not ignored (--ignore-field, repeatable) differs. The
per-field counts are always computed over all compared fields, ignored or not, so the effect
of ignoring a field stays visible.

Age: the publication day is the UTC date of :updated_at in the AFTER row; the age is that day
minus the date of created_date (New York local time), in the buckets of ingestion/ages.py,
the same as ingestion/measure_updates.py.

Edge cases:
  - A key that appears more than once in a file with identical rows is used once; with
    different rows it is ambiguous and left out of the comparison.
  - AFTER keys that are not in BEFORE are counted as new; BEFORE keys that are not in AFTER
    were not touched and are ignored.
  - Rows without created_date are counted separately; AFTER rows without :updated_at have no
    publication day and are counted, but not compared.

Memory: AFTER is held in memory; BEFORE is streamed, and only the rows whose key is in AFTER
are kept, so memory grows with AFTER, not with BEFORE.

Output: a table on stdout and a JSON file (--output), written atomically. Schema version 1:
  schema_version, inputs (before/after: path, size_bytes, rows, sha256), ignored_fields,
  system_fields, summary, field_changes, days
Each day has publication_day, compared, changed, unchanged, new, changed_share,
age_buckets (per bucket: compared, changed, changed_share) and missing_created_date.

Exit codes:
  0  The file was written.
  1  An input file could not be read or parsed, or the output could not be written (also when
     --output was created during the run).
  2  Usage error (argparse exits with 2), or --output exists and --overwrite was not given.
"""

import argparse
import hashlib
import json
import logging
import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ingestion.ages import AGE_LABELS, age_bucket, age_days
from ingestion.errors import describe_error
from ingestion.output import aligned, write_record

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SYSTEM_FIELDS = frozenset({":id", ":version", ":created_at", ":updated_at"})

Row = dict[str, Any]
Record = dict[str, Any]


@dataclass
class FileStats:
    """Provenance of one input file, filled while it is read."""

    path: str
    size_bytes: int
    rows: int = 0
    sha256: str = ""


@dataclass
class Counts:
    compared: int = 0
    changed: int = 0

    def add(self, changed: bool) -> None:
        self.compared += 1
        self.changed += int(changed)

    def as_dict(self) -> dict[str, Any]:
        share = round(self.changed / self.compared, 4) if self.compared else None
        return {"compared": self.compared, "changed": self.changed, "changed_share": share}


@dataclass
class DayCounts:
    total: Counts = field(default_factory=Counts)
    new: int = 0
    buckets: dict[str, Counts] = field(
        default_factory=lambda: {label: Counts() for label in AGE_LABELS}
    )
    missing_created_date: Counts = field(default_factory=Counts)


def read_jsonl(path: Path, stats: FileStats) -> Iterator[Row]:
    """Yield the rows of a JSON Lines file while counting them and hashing the bytes."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for number, line in enumerate(f, start=1):
            digest.update(line)
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"{path}: line {number} is not valid JSON") from exc
            if not isinstance(row, dict) or "unique_key" not in row:
                raise ValueError(f"{path}: line {number} is not an object with unique_key")
            stats.rows += 1
            yield row
    stats.sha256 = digest.hexdigest()


def publication_day(row: Row) -> date | None:
    """The UTC date of :updated_at, for example 2026-12-03 for 2026-12-03T02:33:02.204Z."""
    value = row.get(":updated_at")
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC).date()


def changed_fields(before: Row, after: Row) -> list[str]:
    """Non-system fields whose value differs; a missing field means null."""
    fields = (before.keys() | after.keys()) - SYSTEM_FIELDS
    return sorted(name for name in fields if before.get(name) != after.get(name))


def load_after(path: Path, stats: FileStats) -> tuple[dict[str, Row], set[str]]:
    """All AFTER rows by key, and the keys that appear more than once with different rows."""
    rows: dict[str, Row] = {}
    ambiguous: set[str] = set()
    for row in read_jsonl(path, stats):
        key = row["unique_key"]
        if key in rows and rows[key] != row:
            ambiguous.add(key)
        rows.setdefault(key, row)
    return rows, ambiguous


def stream_before(
    path: Path, stats: FileStats, wanted: set[str]
) -> tuple[dict[str, Row], set[str]]:
    """BEFORE rows whose key is in wanted, and those keys that appear with different rows."""
    rows: dict[str, Row] = {}
    ambiguous: set[str] = set()
    for row in read_jsonl(path, stats):
        key = row["unique_key"]
        if key not in wanted:
            continue
        if key in rows and rows[key] != row:
            ambiguous.add(key)
        rows.setdefault(key, row)
    return rows, ambiguous


def compare(before_path: Path, after_path: Path, ignored: Sequence[str]) -> Record:
    """Compare the two files and return the record to be written."""
    before_stats = FileStats(str(before_path), before_path.stat().st_size)
    after_stats = FileStats(str(after_path), after_path.stat().st_size)
    after, after_ambiguous = load_after(after_path, after_stats)
    before, before_ambiguous = stream_before(before_path, before_stats, set(after))
    ignored_set = set(ignored)

    days: dict[date, DayCounts] = {}
    field_changes: dict[str, int] = {}
    summary = {
        "after_rows": after_stats.rows,
        "after_keys": len(after),
        "compared": 0,
        "changed": 0,
        "unchanged": 0,
        "new": 0,
        "ambiguous": 0,
        "missing_updated_at": 0,
    }
    for key in sorted(after):
        if key in after_ambiguous or key in before_ambiguous:
            summary["ambiguous"] += 1
            continue
        row = after[key]
        day = publication_day(row)
        if day is None:
            summary["missing_updated_at"] += 1
            continue
        counts = days.setdefault(day, DayCounts())
        if key not in before:
            summary["new"] += 1
            counts.new += 1
            continue

        differing = changed_fields(before[key], row)
        for name in differing:
            field_changes[name] = field_changes.get(name, 0) + 1
        changed = any(name not in ignored_set for name in differing)
        summary["compared"] += 1
        summary["changed" if changed else "unchanged"] += 1
        counts.total.add(changed)
        created = row.get("created_date")
        if isinstance(created, str):
            counts.buckets[age_bucket(age_days(day, created))].add(changed)
        else:
            counts.missing_created_date.add(changed)

    return {
        "schema_version": SCHEMA_VERSION,
        "inputs": {
            "before": vars(before_stats),
            "after": vars(after_stats),
        },
        "ignored_fields": sorted(ignored_set),
        "system_fields": sorted(SYSTEM_FIELDS),
        "summary": summary,
        "field_changes": dict(sorted(field_changes.items(), key=lambda item: (-item[1], item[0]))),
        "days": [day_record(day, counts) for day, counts in sorted(days.items())],
    }


def day_record(day: date, counts: DayCounts) -> Record:
    total = counts.total.as_dict()
    return {
        "publication_day": day.isoformat(),
        "compared": total["compared"],
        "changed": total["changed"],
        "unchanged": total["compared"] - total["changed"],
        "new": counts.new,
        "changed_share": total["changed_share"],
        "age_buckets": {label: c.as_dict() for label, c in counts.buckets.items()},
        "missing_created_date": counts.missing_created_date.as_dict(),
    }


def percent(share: float | None) -> str:
    return "-" if share is None else f"{share * 100:.1f}%"


def format_table(record: Record, top_fields: int = 10) -> str:
    """Summary, then per publication day the changed share by age bucket, then top fields."""
    summary = record["summary"]
    ignored = record["ignored_fields"]
    lines = [
        f"before: {record['inputs']['before']['path']} ({record['inputs']['before']['rows']} rows)",
        f"after:  {record['inputs']['after']['path']} ({record['inputs']['after']['rows']} rows)",
        f"ignored fields: {', '.join(ignored) if ignored else '(none)'}",
        (
            f"compared {summary['compared']}, changed {summary['changed']}, "
            f"unchanged {summary['unchanged']}, new {summary['new']}, "
            f"ambiguous {summary['ambiguous']}, without :updated_at {summary['missing_updated_at']}"
        ),
    ]
    for day in record["days"]:
        lines += ["", f"publication day {day['publication_day']}:"]
        table = [["age", "compared", "changed", "share"]]
        for label in AGE_LABELS:
            bucket = day["age_buckets"][label]
            table.append(
                [
                    label,
                    str(bucket["compared"]),
                    str(bucket["changed"]),
                    percent(bucket["changed_share"]),
                ]
            )
        missing = day["missing_created_date"]
        table.append(
            [
                "no created_date",
                str(missing["compared"]),
                str(missing["changed"]),
                percent(missing["changed_share"]),
            ]
        )
        table.append(
            ["all", str(day["compared"]), str(day["changed"]), percent(day["changed_share"])]
        )
        lines += aligned(table, indent="  ")
        lines.append(f"  new rows (key not in before): {day['new']}")

    lines += ["", f"most often changed fields (all fields, top {top_fields}):"]
    fields = [["field", "rows", ""]]
    for name, count in list(record["field_changes"].items())[:top_fields]:
        fields.append([name, str(count), "ignored" if name in ignored else ""])
    lines += aligned(fields, indent="  ")
    return "\n".join(lines)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare two JSONL snapshots and measure the age of the changed rows."
    )
    parser.add_argument("--before", type=Path, required=True, help="earlier snapshot (JSONL)")
    parser.add_argument("--after", type=Path, required=True, help="later snapshot (JSONL)")
    parser.add_argument("--output", type=Path, required=True, help="JSON output file")
    parser.add_argument(
        "--ignore-field",
        dest="ignored_fields",
        action="append",
        default=[],
        metavar="NAME",
        help="field that does not count as a change (repeatable)",
    )
    parser.add_argument(
        "--overwrite", action="store_true", help="replace an existing --output file"
    )
    args = parser.parse_args(argv)
    for name in ("before", "after"):
        if not getattr(args, name).is_file():
            parser.error(f"--{name} is not a file: {getattr(args, name)}")
    system = sorted(set(args.ignored_fields) & SYSTEM_FIELDS)
    if system:
        parser.error(f"system fields are never compared, so they cannot be ignored: {system}")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, compare the files, print the table and write the JSON file."""
    args = parse_args(argv)
    if not args.overwrite and os.path.lexists(args.output):
        logger.error("%s exists; use --overwrite to replace it", args.output)
        return 2
    try:
        record = compare(args.before, args.after, args.ignored_fields)
    except (OSError, ValueError) as exc:
        logger.error("%s", describe_error(exc))
        return 1

    print(format_table(record))
    try:
        write_record(record, args.output, overwrite=args.overwrite)
    except OSError as exc:
        logger.error("Could not write %s: %s", args.output, describe_error(exc))
        return 1
    logger.info("Wrote %s", args.output)
    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    raise SystemExit(main())
