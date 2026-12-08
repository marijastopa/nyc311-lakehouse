"""Tests for the report on the scheduled measure-source runs (synthetic captures, no network)."""

import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ingestion.schedule_report import build_report, main, slots_in, statistics

SHA = "a" * 40
DAY = "2026-12-04"
SECTIONS = ("freshness", "count", "batches")


def at(day: str, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime.fromisoformat(day).replace(hour=hour, minute=minute, second=second, tzinfo=UTC)


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_run(
    run_id: int,
    created: datetime,
    *,
    event: str = "schedule",
    status: str = "completed",
    conclusion: str | None = "success",
    attempt: int = 1,
    head_sha: str = SHA,
) -> dict[str, Any]:
    return {
        "id": run_id,
        "event": event,
        "status": status,
        "conclusion": conclusion,
        "created_at": iso(created),
        "run_started_at": iso(created + timedelta(seconds=30)),
        "updated_at": iso(created + timedelta(minutes=15)),
        "run_attempt": attempt,
        "head_sha": head_sha,
    }


def measurement(
    started: datetime,
    *,
    dataset: str = "erm2-nwe9",
    revision: str = SHA,
    max_minutes: int = 10,
    skipped: dict[str, int] | None = None,
    without_answers: tuple[str, ...] = (),
) -> tuple[str, dict[str, Any]]:
    """A branch path and a measure_source file started at the given time."""
    record: dict[str, Any] = {
        "schema_version": 1,
        "dataset_id": dataset,
        "revision": revision,
        "started_at": started.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "settings": {"max_minutes": max_minutes},
    }
    for section in SECTIONS:
        first = {"sample": 1, "error": "HTTP 500"} if section in without_answers else {"value": 1}
        skips = (skipped or {}).get(section, 0)
        record[section] = {
            "samples": [first]
            + [{"sample": i, "error": "skipped: run time budget exhausted"} for i in range(skips)]
        }
    path = f"{dataset}/{started:%Y}/{started:%m}/{started:%Y-%m-%dT%H%M%SZ}.json"
    return path, record


def published_by(run: dict[str, Any], **options: Any) -> tuple[str, dict[str, Any]]:
    """A file written during the run, one minute after it started."""
    started = datetime.fromisoformat(run["run_started_at"]) + timedelta(minutes=1)
    return measurement(started, **options)


def write_capture(
    tmp_path: Path,
    runs: list[dict[str, Any]],
    files: Sequence[tuple[str, Any]] = (),
    total_count: int | None = None,
) -> Path:
    capture = tmp_path / "capture"
    (capture / "branch").mkdir(parents=True)
    (capture / "branch-commit.txt").write_text("c0ffee\n", encoding="utf-8")
    (capture / "captured-at.txt").write_text("2026-12-11T08:00:00Z\n", encoding="utf-8")
    pages = [
        {"total_count": len(runs) if total_count is None else total_count, "workflow_runs": runs}
    ]
    (capture / "runs.json").write_text(json.dumps(pages), encoding="utf-8")
    for path, content in files:
        target = capture / "branch" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else json.dumps(content)
        target.write_text(text, encoding="utf-8")
    return capture


def report(
    tmp_path: Path,
    runs: list[dict[str, Any]],
    files: Sequence[tuple[str, Any]] = (),
    start: str = DAY,
    end: str = "2026-12-05",
) -> dict[str, Any]:
    capture = write_capture(tmp_path, runs, files)
    return build_report(capture, date.fromisoformat(start), date.fromisoformat(end))


def slot_row(result: dict[str, Any], slot: str) -> dict[str, Any]:
    return next(row for row in result["slots"] if row["slot"] == slot)


# Slots


def test_one_day_has_eight_slots_at_minute_17() -> None:
    slots = slots_in(date(2026, 12, 4), date(2026, 12, 5))

    assert [slot.hour for slot in slots] == [0, 3, 6, 9, 12, 15, 18, 21]
    assert {slot.minute for slot in slots} == {17}


def test_end_is_exclusive() -> None:
    slots = slots_in(date(2026, 12, 4), date(2026, 12, 6))

    assert len(slots) == 16
    assert slots[-1] == at("2026-12-05", 21, 17)


def test_range_across_a_month_boundary() -> None:
    slots = slots_in(date(2026, 11, 30), date(2026, 12, 2))

    assert (slots[0], slots[-1]) == (at("2026-11-30", 0, 17), at("2026-12-01", 21, 17))


# Matching runs to slots


def test_no_runs_leaves_every_slot_missing(tmp_path: Path) -> None:
    result = report(tmp_path, [])

    assert result["summary"]["missing_slots"] == 8
    assert all(row["run_id"] is None for row in result["slots"])
    assert result["days"] == [
        {
            "day": DAY,
            "slots": 8,
            "scheduled_runs": 0,
            "missing_slots": 8,
            "published": False,
            "manual_runs": 0,
        }
    ]


@pytest.mark.parametrize(
    ("created", "slot", "delay"),
    [
        (at(DAY, 3, 17), "2026-12-04T03:17:00Z", 0),
        (at(DAY, 3, 16, 59), "2026-12-04T00:17:00Z", 3 * 3600 - 1),
        (at(DAY, 6, 16), "2026-12-04T03:17:00Z", 2 * 3600 + 59 * 60),
    ],
    ids=["at the slot", "one second before a slot", "2 h 59 min late"],
)
def test_run_belongs_to_the_latest_slot_at_or_before_it(
    tmp_path: Path, created: datetime, slot: str, delay: int
) -> None:
    [run] = report(tmp_path, [make_run(1, created)])["runs"]

    assert (run["slot"], run["delay_seconds"], run["queue_seconds"]) == (slot, delay, 30)


def test_runs_for_slots_outside_the_range_are_only_counted(tmp_path: Path) -> None:
    runs = [make_run(1, at(DAY, 0, 10)), make_run(2, at("2026-12-05", 0, 20))]

    result = report(tmp_path, runs)

    assert result["runs"] == []
    assert result["summary"]["runs_outside_range"] == 2


def test_second_run_in_a_slot_is_an_extra_run(tmp_path: Path) -> None:
    runs = [make_run(1, at(DAY, 3, 20)), make_run(2, at(DAY, 3, 40))]

    result = report(tmp_path, runs)

    assert [run["extra_run"] for run in result["runs"]] == [False, True]
    assert slot_row(result, "2026-12-04T03:17:00Z")["extra_run_ids"] == [2]
    assert result["summary"]["extra_runs"] == 1


def test_rerun_is_not_an_extra_run(tmp_path: Path) -> None:
    [run] = report(tmp_path, [make_run(1, at(DAY, 3, 20), attempt=2)])["runs"]

    assert (run["attempts"], run["extra_run"]) == (2, False)


def test_manual_run_is_never_matched_to_a_slot(tmp_path: Path) -> None:
    result = report(tmp_path, [make_run(1, at(DAY, 3, 20), event="workflow_dispatch")])

    assert result["runs"][0]["slot"] is None
    assert slot_row(result, "2026-12-04T03:17:00Z")["run_id"] is None
    assert result["days"][0]["manual_runs"] == 1
    assert result["summary"]["manual_runs"] == 1


# Outcomes


@pytest.mark.parametrize(
    ("status", "conclusion", "with_file", "outcome"),
    [
        ("completed", "success", True, "published"),
        ("completed", "failure", True, "published_partial"),
        ("completed", "failure", False, "no_data"),
        ("completed", "timed_out", False, "no_data"),
        ("completed", "cancelled", False, "cancelled"),
        ("in_progress", None, False, "in_progress"),
    ],
)
def test_outcome(
    tmp_path: Path, status: str, conclusion: str | None, with_file: bool, outcome: str
) -> None:
    run = make_run(7, at(DAY, 3, 20), status=status, conclusion=conclusion)
    files = [published_by(run)] if with_file else []

    result = report(tmp_path, [run], files)

    assert result["runs"][0]["outcome"] == outcome
    assert result["summary"]["no_data_run_ids"] == ([7] if outcome == "no_data" else [])


def test_partial_run_lists_its_sections_without_answers(tmp_path: Path) -> None:
    run = make_run(1, at(DAY, 3, 20), conclusion="failure")

    [described] = report(tmp_path, [run], [published_by(run, without_answers=("count",))])["runs"]

    assert described["sections_without_answers"] == {"erm2-nwe9": ["count"]}


def test_file_outside_every_run_is_an_orphan(tmp_path: Path) -> None:
    run = make_run(1, at(DAY, 3, 20))
    path, record = measurement(at(DAY, 9, 0))

    result = report(tmp_path, [run], [(path, record)])

    assert result["summary"]["orphan_files"] == [path]
    assert result["runs"][0]["outcome"] == "no_data"


def test_revision_that_differs_from_head_sha_is_reported(tmp_path: Path) -> None:
    run = make_run(3, at(DAY, 3, 20))

    result = report(tmp_path, [run], [published_by(run, revision="b" * 40)])

    assert result["runs"][0]["revision_mismatch"] is True
    assert result["summary"]["revision_mismatch_run_ids"] == [3]


def test_run_without_run_started_at_is_matched_from_created_at(tmp_path: Path) -> None:
    pending = make_run(1, at(DAY, 3, 20))
    pending["run_started_at"] = None
    path, record = measurement(at(DAY, 3, 21))

    result = report(tmp_path, [pending, make_run(2, at(DAY, 6, 20))], [(path, record)])

    first = result["runs"][0]
    assert first["queue_seconds"] is None
    assert (first["outcome"], first["files"]) == ("published", [path])
    assert result["summary"]["queue_seconds"] == {"min": 30, "median": 30, "p90": 30, "max": 30}


# Budget


def test_skipped_samples_are_counted_per_section(tmp_path: Path) -> None:
    run = make_run(1, at(DAY, 3, 20))
    files = [published_by(run, max_minutes=20, skipped={"batches": 3})]

    result = report(tmp_path, [run], files)

    [described] = result["runs"]
    assert described["skipped_samples"] == {"erm2-nwe9": {"freshness": 0, "count": 0, "batches": 3}}
    assert (described["budget_exhausted"], described["max_minutes"]) == (True, 20)
    assert result["summary"]["skipped_samples"] == {"freshness": 0, "count": 0, "batches": 3}
    assert result["summary"]["budget_exhausted_runs"] == 1


def test_run_without_skips_did_not_exhaust_the_budget(tmp_path: Path) -> None:
    run = make_run(1, at(DAY, 3, 20))

    [described] = report(tmp_path, [run], [published_by(run)])["runs"]

    assert described["budget_exhausted"] is False


# Done criterion of #18


def week_of_runs(
    manual_days: frozenset[int] = frozenset(), empty_days: frozenset[int] = frozenset()
) -> tuple[list[dict[str, Any]], list[tuple[str, Any]]]:
    """One run a day for 2026-12-04 to 2026-12-10, each publishing one file."""
    runs, files = [], []
    for offset in range(7):
        if offset in empty_days:
            continue
        day = (date(2026, 12, 4) + timedelta(days=offset)).isoformat()
        event = "workflow_dispatch" if offset in manual_days else "schedule"
        run = make_run(offset + 1, at(day, 3, 20), event=event)
        runs.append(run)
        files.append(published_by(run))
    return runs, files


def test_seven_published_days_meet_the_done_criterion(tmp_path: Path) -> None:
    runs, files = week_of_runs()

    summary = report(tmp_path, runs, files, end="2026-12-11")["summary"]

    assert (summary["longest_published_streak_days"], summary["done_criterion_met"]) == (7, True)


def test_day_without_a_published_scheduled_run_breaks_the_streak(tmp_path: Path) -> None:
    runs, files = week_of_runs(empty_days=frozenset({3}))

    summary = report(tmp_path, runs, files, end="2026-12-11")["summary"]

    assert (summary["longest_published_streak_days"], summary["done_criterion_met"]) == (3, False)


def test_day_published_only_by_a_manual_run_does_not_count(tmp_path: Path) -> None:
    runs, files = week_of_runs(manual_days=frozenset({3}))

    result = report(tmp_path, runs, files, end="2026-12-11")

    assert result["days"][3]["published"] is False
    assert result["summary"]["longest_published_streak_days"] == 3
    assert result["summary"]["manual_runs"] == 1


def test_percentiles_use_the_nearest_rank() -> None:
    assert statistics([4, 1, 3, 2]) == {"min": 1, "median": 2, "p90": 4, "max": 4}
    assert statistics([15, 20, 35, 40, 50]) == {"min": 15, "median": 35, "p90": 50, "max": 50}
    assert statistics(list(range(1, 11))) == {"min": 1, "median": 5, "p90": 9, "max": 10}
    assert statistics([]) == {"min": None, "median": None, "p90": None, "max": None}


# Inputs


def test_unknown_branch_files_are_reported(tmp_path: Path) -> None:
    files = [("README.md", "# measurements\n"), ("notes.txt", "x"), ("erm2-nwe9/run.json", "{}")]

    result = report(tmp_path, [], files)

    assert result["summary"]["unknown_files"] == ["erm2-nwe9/run.json", "notes.txt"]
    assert result["inputs"]["branch_files"] == 0


def run_main(capture: Path, out: Path, *extra: str) -> int:
    args = ["--capture-dir", str(capture), "--start", DAY, "--end", "2026-12-05"]
    return main([*args, "--output", str(out), *extra])


def test_runs_that_do_not_add_up_to_total_count_exit_1(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    capture = write_capture(tmp_path, [make_run(1, at(DAY, 3, 20))], total_count=3)

    assert run_main(capture, tmp_path / "out.json") == 1

    assert "1 runs in the pages, but total_count is 3" in caplog.text
    assert not (tmp_path / "out.json").exists()


def test_run_without_a_required_field_exits_1(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    run = make_run(5, at(DAY, 3, 20))
    del run["head_sha"]

    assert run_main(write_capture(tmp_path, [run]), tmp_path / "out.json") == 1

    assert "run 5 has no head_sha" in caplog.text


@pytest.mark.parametrize("name", ["branch-commit.txt", "captured-at.txt"])
def test_missing_capture_file_exits_1(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    capture = write_capture(tmp_path, [])
    (capture / name).unlink()

    assert run_main(capture, tmp_path / "out.json") == 1

    assert name in caplog.text


def write_runs_json(capture: Path, content: Any) -> None:
    (capture / "runs.json").write_text(json.dumps(content), encoding="utf-8")


def test_runs_from_several_pages_are_all_read(tmp_path: Path) -> None:
    first, second = make_run(1, at(DAY, 3, 20)), make_run(2, at(DAY, 6, 20))
    capture = write_capture(tmp_path, [])
    write_runs_json(
        capture,
        [
            {"total_count": 2, "workflow_runs": [first]},
            {"total_count": 2, "workflow_runs": [second]},
        ],
    )

    result = build_report(capture, date(2026, 12, 4), date(2026, 12, 5))

    assert [run["run_id"] for run in result["runs"]] == [1, 2]


@pytest.mark.parametrize(
    "content",
    [
        {"total_count": 1, "workflow_runs": [make_run(1, at(DAY, 3, 20))]},
        [{"total_count": 1}],
    ],
    ids=["not slurped", "page without workflow_runs"],
)
def test_runs_json_with_another_shape_exits_1(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: Any
) -> None:
    capture = write_capture(tmp_path, [])
    write_runs_json(capture, content)

    assert run_main(capture, tmp_path / "out.json") == 1

    assert "runs.json: expected a list of pages with total_count and workflow_runs" in caplog.text


def test_run_that_is_not_an_object_exits_1(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    capture = write_capture(tmp_path, [])
    write_runs_json(capture, [{"total_count": 1, "workflow_runs": ["not a run"]}])

    assert run_main(capture, tmp_path / "out.json") == 1

    assert "a run is not an object: 'not a run'" in caplog.text


def break_runs_json(capture: Path) -> str:
    (capture / "runs.json").write_text("{not json", encoding="utf-8")
    return "runs.json"


def drop_max_minutes(capture: Path) -> str:
    path, record = measurement(at(DAY, 3, 21))
    del record["settings"]["max_minutes"]
    target = capture / "branch" / path
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(record), encoding="utf-8")
    return path


def remove_branch_folder(capture: Path) -> str:
    (capture / "branch").rmdir()
    return "branch"


@pytest.mark.parametrize(
    "break_capture",
    [break_runs_json, drop_max_minutes, remove_branch_folder],
    ids=["invalid runs.json", "branch file without a field", "no branch folder"],
)
def test_broken_capture_exits_1_and_names_the_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, break_capture: Callable[[Path], str]
) -> None:
    capture = write_capture(tmp_path, [])
    named = break_capture(capture)

    assert run_main(capture, tmp_path / "out.json") == 1

    assert named in caplog.text


# Command line


def test_main_prints_the_table_and_writes_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = make_run(1, at(DAY, 3, 20))
    capture = write_capture(tmp_path, [run], [published_by(run)])
    out = tmp_path / "out.json"

    assert run_main(capture, out) == 0

    table = capsys.readouterr().out
    assert "day         slots  scheduled  missing  published  manual" in table
    assert "2026-12-04  8      1          7        yes        0" in table
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["schema_version"] == 1
    assert record["inputs"] == {
        "capture_dir": str(capture),
        "branch_commit": "c0ffee",
        "captured_at": "2026-12-11T08:00:00Z",
        "runs_sha256": hashlib.sha256((capture / "runs.json").read_bytes()).hexdigest(),
        "branch_files": 1,
        "start": DAY,
        "end": "2026-12-05",
    }
    assert list(record) == ["schema_version", "inputs", "days", "slots", "runs", "summary"]


def test_existing_output_exits_2_before_reading_the_capture(tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    out.write_bytes(b"earlier report\n")

    assert run_main(tmp_path / "no-capture", out) == 2

    assert out.read_bytes() == b"earlier report\n"


def test_start_not_before_end_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(
            ["--capture-dir", str(tmp_path), "--start", DAY, "--end", DAY]
            + ["--output", str(tmp_path / "out.json")]
        )

    assert excinfo.value.code == 2
