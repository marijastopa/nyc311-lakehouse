"""Report how the scheduled measure-source workflow ran: slots, delays and outcomes (#18).

Usage:
  uv run python -m ingestion.schedule_report --capture-dir data/schedule/2026-12-11 \
      --start 2026-12-04 --end 2026-12-11 --output data/schedule/report.json [--overwrite]

Local and read-only: no API, no token, no git. The capture folder is made by the commands in
docs/source-measurements.md ("Capture the scheduled runs") and holds:
  branch/            the measurements branch at one commit (git archive)
  branch-commit.txt  that commit (git rev-parse origin/measurements)
  captured-at.txt    the capture time (date -u)
  runs.json          the runs of measure-source.yml (gh api --paginate --slurp): a list of
                     pages, each with total_count and workflow_runs

Definitions (UTC; the cron "17 */3 * * *" has no time zone):
  slot         HH:17 for HH = 0, 3, ..., 21, from --start 00:00 (inclusive) to --end 00:00
               (exclusive)
  slot of a run  a schedule run belongs to the latest slot at or before its created_at. A run
               more than 3 hours late cannot be told from a run for the next slot; the maximum
               delay shows whether that can have happened. A workflow_dispatch (manual) run is
               never matched to a slot. A second schedule run in a slot is an extra run.
  delay        created_at minus the slot
  queue time   run_started_at minus created_at; null when run_started_at is null, and left out
               of the statistics
  files of a run  branch files whose started_at lies within [run_started_at, updated_at] of the
               run, or [created_at, updated_at] when run_started_at is null. run_started_at is
               the start of the latest attempt, so files of an earlier attempt are reported as
               orphan files. Each file's revision is compared with the run's head_sha. A
               mismatch is informational: it is expected for a manual run started from another
               branch (measure-source.yml always checks out main) and when main moved between
               the run's creation and its checkout.
  outcome      in_progress        the run is not completed
               published          files, conclusion success
               published_partial  files, any other conclusion (usually measure_source exited
                                  1; the sections without an answer are listed)
               cancelled          no files, conclusion cancelled (for example a pending run
                                  replaced in the concurrency group)
               no_data            no files, any other conclusion; these run IDs are listed so
                                  their logs can be read
  budget exhausted  a file has a sample whose error starts with "skipped" (measure_source
               records samples not started within --max-minutes that way)
  streak       consecutive days in the range on which a schedule run published data (published
               or published_partial); manual runs never count. The done criterion of #18 is a
               streak of at least 7 days.
  percentiles  median and 90th percentile by the nearest-rank method: the value at position
               ceil(p * n) of the n sorted values (1-based). With no values, all statistics are
               null.

Output: a table on stdout and a JSON file (--output), written atomically. Schema version 1:
  schema_version, inputs (capture_dir, branch_commit, captured_at, runs_sha256, branch_files,
  start, end), days, slots, runs, summary
Each day has day, slots, scheduled_runs, missing_slots, published and manual_runs. Each slot
has slot, run_id, delay_seconds, outcome and extra_run_ids. Each run has run_id, event,
created_at, slot, delay_seconds, queue_seconds, attempts, status, conclusion, outcome,
extra_run, files, max_minutes, skipped_samples (per dataset and section), budget_exhausted,
sections_without_answers (per dataset) and revision_mismatch. The summary counts the slots,
runs by event and outcome, extra runs, re-runs and runs outside the range; it gives delay and
queue-time statistics (min, median, p90, max), the budget-exhausted runs and skipped samples
per section, the no_data, revision-mismatch and orphan lists, unknown branch files, and the
streak. Times are in seconds.

Exit codes:
  0  The report was written.
  1  The capture could not be read or is inconsistent (a missing file or field, or runs that
     do not add up to total_count), or the output could not be written.
  2  Usage error (argparse exits with 2), or --output exists and --overwrite was not given.
"""

import argparse
import hashlib
import json
import logging
import math
import os
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from ingestion.errors import describe_error
from ingestion.output import Record, aligned, write_record

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SLOT_HOURS = 3
SLOT_MINUTE = 17
SECTIONS = ("freshness", "count", "batches")
PUBLISHED = ("published", "published_partial")
STREAK_FOR_DONE = 7
RUN_FIELDS = (
    "id",
    "event",
    "status",
    "conclusion",
    "created_at",
    "run_started_at",
    "updated_at",
    "run_attempt",
    "head_sha",
)
# Layout of the measurements branch, as the publish job of measure-source.yml enforces it.
BRANCH_FILE = re.compile(
    r"[a-z0-9]{4}-[a-z0-9]{4}/[0-9]{4}/[0-9]{2}/[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z\.json"
)
KNOWN_BRANCH_FILES = frozenset({"README.md"})


@dataclass(frozen=True)
class BranchFile:
    path: str
    started_at: datetime
    dataset_id: str
    revision: str | None
    max_minutes: int
    skipped: dict[str, int]
    sections_without_answers: list[str]


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def format_time(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def slots_in(start: date, end: date) -> list[datetime]:
    """Every cron slot from start 00:00 (inclusive) to end 00:00 (exclusive), in UTC."""
    first = datetime.combine(start, time(0, SLOT_MINUTE), UTC)
    count = (end - start).days * (24 // SLOT_HOURS)
    return [first + timedelta(hours=SLOT_HOURS * i) for i in range(count)]


def slot_of(created_at: datetime) -> datetime:
    """The latest cron slot at or before created_at."""
    shifted = created_at - timedelta(minutes=SLOT_MINUTE)
    hour = shifted.hour - shifted.hour % SLOT_HOURS
    return shifted.replace(hour=hour, minute=SLOT_MINUTE, second=0, microsecond=0)


def nearest_rank(values: Sequence[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[math.ceil(p * len(ordered)) - 1]


def statistics(values: Sequence[float]) -> dict[str, float | None]:
    if not values:
        return {"min": None, "median": None, "p90": None, "max": None}
    return {
        "min": min(values),
        "median": nearest_rank(values, 0.5),
        "p90": nearest_rank(values, 0.9),
        "max": max(values),
    }


def longest_streak(flags: Sequence[bool]) -> int:
    best = current = 0
    for flag in flags:
        current = current + 1 if flag else 0
        best = max(best, current)
    return best


def read_text(capture_dir: Path, name: str) -> str:
    return (capture_dir / name).read_text(encoding="utf-8").strip()


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{path}: {describe_error(exc)}") from exc


def is_page(page: Any) -> bool:
    return (
        isinstance(page, dict)
        and "total_count" in page
        and isinstance(page.get("workflow_runs"), list)
    )


def load_runs(path: Path) -> list[dict[str, Any]]:
    """The runs of all pages, after checking their shape and that they add up to total_count."""
    pages = load_json(path)
    if not isinstance(pages, list) or not all(is_page(page) for page in pages):
        raise ValueError(
            f"{path}: expected a list of pages with total_count and workflow_runs "
            "(gh api --paginate --slurp)"
        )
    runs = [run for page in pages for run in page["workflow_runs"]]
    total = pages[0]["total_count"] if pages else 0
    if len(runs) != total:
        raise ValueError(f"{path}: {len(runs)} runs in the pages, but total_count is {total}")
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError(f"{path}: a run is not an object: {run!r}")
        missing = [name for name in RUN_FIELDS if name not in run]
        if missing:
            raise ValueError(f"{path}: run {run.get('id')} has no {', '.join(missing)}")
    return runs


def read_branch_file(path: Path, relative: str) -> BranchFile:
    record = load_json(path)
    try:
        skipped = {
            section: sum(
                str(sample.get("error", "")).startswith("skipped")
                for sample in record[section]["samples"]
            )
            for section in SECTIONS
        }
        return BranchFile(
            path=relative,
            started_at=parse_time(record["started_at"]),
            dataset_id=record["dataset_id"],
            revision=record["revision"],
            max_minutes=record["settings"]["max_minutes"],
            skipped=skipped,
            sections_without_answers=[
                section
                for section in SECTIONS
                if all("error" in sample for sample in record[section]["samples"])
            ],
        )
    except KeyError as exc:
        raise ValueError(f"{relative}: missing field {exc}") from exc


def load_branch(branch_dir: Path) -> tuple[list[BranchFile], list[str]]:
    """The measurement files on the branch, and the paths that match no known layout."""
    if not branch_dir.is_dir():
        raise ValueError(f"{branch_dir} is not a folder")
    files, unknown = [], []
    for path in sorted(p for p in branch_dir.rglob("*") if p.is_file()):
        relative = path.relative_to(branch_dir).as_posix()
        if BRANCH_FILE.fullmatch(relative):
            files.append(read_branch_file(path, relative))
        elif relative not in KNOWN_BRANCH_FILES:
            unknown.append(relative)
    return files, unknown


def window_start(run: dict[str, Any]) -> datetime:
    return parse_time(run["run_started_at"] or run["created_at"])


def match_files(
    runs: list[dict[str, Any]], files: list[BranchFile]
) -> tuple[dict[int, list[BranchFile]], list[BranchFile]]:
    """Files by run ID, and the files in no run's window (orphans)."""
    matched: dict[int, list[BranchFile]] = {}
    orphans = []
    for file in files:
        owners = [
            run
            for run in runs
            if window_start(run) <= file.started_at <= parse_time(run["updated_at"])
        ]
        if owners:
            owner = max(owners, key=window_start)
            matched.setdefault(owner["id"], []).append(file)
        else:
            orphans.append(file)
    return matched, orphans


def outcome_of(run: dict[str, Any], files: list[BranchFile]) -> str:
    if run["status"] != "completed":
        return "in_progress"
    if files:
        return "published" if run["conclusion"] == "success" else "published_partial"
    return "cancelled" if run["conclusion"] == "cancelled" else "no_data"


def describe_run(
    run: dict[str, Any], files: list[BranchFile], slot: datetime | None
) -> dict[str, Any]:
    created = parse_time(run["created_at"])
    return {
        "run_id": run["id"],
        "event": run["event"],
        "created_at": run["created_at"],
        "slot": format_time(slot) if slot else None,
        "delay_seconds": (created - slot).total_seconds() if slot else None,
        "queue_seconds": (
            (parse_time(run["run_started_at"]) - created).total_seconds()
            if run["run_started_at"]
            else None
        ),
        "attempts": run["run_attempt"],
        "status": run["status"],
        "conclusion": run["conclusion"],
        "outcome": outcome_of(run, files),
        "extra_run": False,
        "files": [file.path for file in files],
        "max_minutes": files[0].max_minutes if files else None,
        "skipped_samples": {file.dataset_id: file.skipped for file in files},
        "budget_exhausted": any(sum(file.skipped.values()) for file in files),
        "sections_without_answers": {
            file.dataset_id: file.sections_without_answers
            for file in files
            if file.sections_without_answers
        },
        "revision_mismatch": any(file.revision != run["head_sha"] for file in files),
    }


def build_report(capture_dir: Path, start: date, end: date) -> Record:
    runs_path = capture_dir / "runs.json"
    inputs = {
        "capture_dir": str(capture_dir),
        "branch_commit": read_text(capture_dir, "branch-commit.txt"),
        "captured_at": read_text(capture_dir, "captured-at.txt"),
        "runs_sha256": hashlib.sha256(runs_path.read_bytes()).hexdigest(),
    }
    runs = load_runs(runs_path)
    files, unknown = load_branch(capture_dir / "branch")
    inputs |= {"branch_files": len(files), "start": start.isoformat(), "end": end.isoformat()}

    slots = slots_in(start, end)
    in_range = set(slots)
    files_by_run, orphans = match_files(runs, files)
    described, outside = [], 0
    for run in sorted(runs, key=lambda run: (run["created_at"], run["id"])):
        created = parse_time(run["created_at"])
        slot = slot_of(created) if run["event"] == "schedule" else None
        inside = slot in in_range if slot else start <= created.date() < end
        if not inside:
            outside += 1
            continue
        described.append(describe_run(run, files_by_run.get(run["id"], []), slot))

    slot_rows = {format_time(slot): [] for slot in slots}
    for run in described:
        if run["slot"]:
            slot_rows[run["slot"]].append(run)
    for slot_runs in slot_rows.values():
        for extra in slot_runs[1:]:
            extra["extra_run"] = True

    days = describe_days(start, end, slot_rows, described)
    return {
        "schema_version": SCHEMA_VERSION,
        "inputs": inputs,
        "days": days,
        "slots": [
            {
                "slot": slot,
                "run_id": slot_runs[0]["run_id"] if slot_runs else None,
                "delay_seconds": slot_runs[0]["delay_seconds"] if slot_runs else None,
                "outcome": slot_runs[0]["outcome"] if slot_runs else None,
                "extra_run_ids": [run["run_id"] for run in slot_runs[1:]],
            }
            for slot, slot_runs in slot_rows.items()
        ],
        "runs": described,
        "summary": summarise(described, slot_rows, days, outside, orphans, unknown),
    }


def describe_days(
    start: date, end: date, slot_rows: dict[str, list[Record]], runs: list[Record]
) -> list[Record]:
    days = []
    for offset in range((end - start).days):
        day = (start + timedelta(days=offset)).isoformat()
        day_slots = [slot_runs for slot, slot_runs in slot_rows.items() if slot.startswith(day)]
        scheduled = [run for slot_runs in day_slots for run in slot_runs]
        days.append(
            {
                "day": day,
                "slots": len(day_slots),
                "scheduled_runs": len(scheduled),
                "missing_slots": sum(not slot_runs for slot_runs in day_slots),
                "published": any(run["outcome"] in PUBLISHED for run in scheduled),
                "manual_runs": sum(
                    run["event"] == "workflow_dispatch" and run["created_at"].startswith(day)
                    for run in runs
                ),
            }
        )
    return days


def summarise(
    runs: list[Record],
    slot_rows: dict[str, list[Record]],
    days: list[Record],
    outside: int,
    orphans: list[BranchFile],
    unknown: list[str],
) -> Record:
    scheduled = [run for run in runs if run["event"] == "schedule"]
    skipped: Counter[str] = Counter()
    for run in runs:
        for sections in run["skipped_samples"].values():
            skipped.update(sections)
    streak = longest_streak([day["published"] for day in days])
    return {
        "slots": len(slot_rows),
        "missing_slots": sum(not slot_runs for slot_runs in slot_rows.values()),
        "runs_by_event": dict(Counter(run["event"] for run in runs)),
        "runs_by_outcome": dict(Counter(run["outcome"] for run in runs)),
        "extra_runs": sum(run["extra_run"] for run in runs),
        "reruns": sum(run["attempts"] > 1 for run in runs),
        "runs_outside_range": outside,
        "delay_seconds": statistics([run["delay_seconds"] for run in scheduled]),
        "queue_seconds": statistics(
            [run["queue_seconds"] for run in runs if run["queue_seconds"] is not None]
        ),
        "budget_exhausted_runs": sum(run["budget_exhausted"] for run in runs),
        "skipped_samples": {section: skipped[section] for section in SECTIONS},
        "no_data_run_ids": [run["run_id"] for run in runs if run["outcome"] == "no_data"],
        "revision_mismatch_run_ids": [run["run_id"] for run in runs if run["revision_mismatch"]],
        "orphan_files": [file.path for file in orphans],
        "unknown_files": unknown,
        "longest_published_streak_days": streak,
        "manual_runs": sum(run["event"] == "workflow_dispatch" for run in runs),
        "done_criterion_met": streak >= STREAK_FOR_DONE,
    }


def format_table(report: Record) -> str:
    inputs, summary = report["inputs"], report["summary"]
    lines = [
        f"capture: {inputs['capture_dir']} (branch {inputs['branch_commit']}, "
        f"captured {inputs['captured_at']}, {inputs['branch_files']} branch files)",
        f"range: {inputs['start']} to {inputs['end']} (exclusive)",
        "",
    ]
    rows = [["day", "slots", "scheduled", "missing", "published", "manual"]]
    for day in report["days"]:
        rows.append(
            [
                day["day"],
                str(day["slots"]),
                str(day["scheduled_runs"]),
                str(day["missing_slots"]),
                "yes" if day["published"] else "no",
                str(day["manual_runs"]),
            ]
        )
    lines += aligned(rows)
    lines += ["", *(f"{name}: {json.dumps(value)}" for name, value in summary.items())]
    return "\n".join(lines)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Report slots, delays and outcomes of the scheduled measure-source runs."
    )
    parser.add_argument("--capture-dir", type=Path, required=True, help="capture folder")
    parser.add_argument(
        "--start", type=date.fromisoformat, required=True, help="first UTC day (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--end", type=date.fromisoformat, required=True, help="UTC day after the range"
    )
    parser.add_argument("--output", type=Path, required=True, help="JSON output file")
    parser.add_argument(
        "--overwrite", action="store_true", help="replace an existing --output file"
    )
    args = parser.parse_args(argv)
    if args.start >= args.end:
        parser.error("--start must be earlier than --end")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, read the capture, print the table and write the JSON file."""
    args = parse_args(argv)
    if not args.overwrite and os.path.lexists(args.output):
        logger.error("%s exists; use --overwrite to replace it", args.output)
        return 2
    try:
        report = build_report(args.capture_dir, args.start, args.end)
    except (OSError, ValueError) as exc:
        logger.error("Could not read the capture: %s", describe_error(exc))
        return 1

    print(format_table(report))
    try:
        write_record(report, args.output, overwrite=args.overwrite)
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
