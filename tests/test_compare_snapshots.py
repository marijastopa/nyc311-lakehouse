"""Tests for the local snapshot comparison (no network)."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from ingestion import compare_snapshots
from ingestion.ages import AGE_LABELS
from ingestion.compare_snapshots import FileStats, compare, main, stream_before

PUBLISHED = "2026-12-03T02:33:02.204Z"  # publication day 2026-12-03
BEFORE_TOUCH = "2026-12-02T02:32:44.527Z"


def row(key: str, created: str | None = "2026-11-25T10:00:00.000", **fields: Any) -> dict:
    base = {
        ":id": f"row-{key}",
        ":version": "rv-1",
        ":created_at": "2026-11-26T02:32:33.989Z",
        ":updated_at": BEFORE_TOUCH,
        "unique_key": key,
        "status": "Open",
        "closed_date": "2026-11-27T09:00:00.000",
    }
    if created is not None:
        base["created_date"] = created
    base.update(fields)
    return {name: value for name, value in base.items() if value is not None}


def touched(before: dict, **changes: Any) -> dict:
    """The row after a publication: new system fields, plus the given field changes."""
    after = {**before, ":version": "rv-2", ":updated_at": PUBLISHED, **changes}
    return {name: value for name, value in after.items() if value is not None}


def write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def run_compare(tmp_path: Path, before: list[dict], after: list[dict], *ignored: str) -> dict:
    return compare(
        write_jsonl(tmp_path / "before.jsonl", before),
        write_jsonl(tmp_path / "after.jsonl", after),
        list(ignored),
    )


def test_system_fields_alone_are_not_a_change(tmp_path: Path) -> None:
    before = row("1")

    record = run_compare(tmp_path, [before], [touched(before)])

    assert record["summary"]["compared"] == 1
    assert record["summary"]["changed"] == 0
    assert record["field_changes"] == {}


def test_business_field_change_is_counted(tmp_path: Path) -> None:
    rows = [row("1"), row("2")]
    after = [touched(rows[0], status="Closed"), touched(rows[1])]

    record = run_compare(tmp_path, rows, after)

    assert (record["summary"]["changed"], record["summary"]["unchanged"]) == (1, 1)
    assert record["field_changes"] == {"status": 1}


@pytest.mark.parametrize(
    ("before_fields", "after_changes", "changed"),
    [
        ({}, {"closed_date": None}, True),  # value -> missing
        (
            {"closed_date": None},
            {"closed_date": "2026-12-01T08:00:00.000"},
            True,
        ),  # missing -> value
        ({"closed_date": None}, {}, False),  # missing -> missing
    ],
    ids=["value to missing", "missing to value", "missing to missing"],
)
def test_missing_field_means_null(
    tmp_path: Path, before_fields: dict, after_changes: dict, changed: bool
) -> None:
    before = row("1", **before_fields)

    record = run_compare(tmp_path, [before], [touched(before, **after_changes)])

    assert record["summary"]["changed"] == int(changed)
    assert record["field_changes"] == ({"closed_date": 1} if changed else {})


def test_ignored_fields_do_not_count_but_are_still_reported(tmp_path: Path) -> None:
    rows = [row("1"), row("2"), row("3")]
    after = [
        touched(rows[0], intersection_street_1="MAIN ST"),  # only an ignored field
        touched(rows[1], intersection_street_1="MAIN ST", status="Closed"),  # also a real change
        touched(rows[2]),
    ]

    plain = run_compare(tmp_path, rows, after)
    ignoring = run_compare(tmp_path, rows, after, "intersection_street_1", "intersection_street_2")

    assert plain["summary"]["changed"] == 2
    assert ignoring["summary"]["changed"] == 1
    assert ignoring["ignored_fields"] == ["intersection_street_1", "intersection_street_2"]
    assert (
        plain["field_changes"]
        == ignoring["field_changes"]
        == {
            "intersection_street_1": 2,
            "status": 1,
        }
    )


def test_new_rows_and_untouched_rows(tmp_path: Path) -> None:
    kept, untouched = row("1"), row("2")
    new = touched(row("3"))

    record = run_compare(tmp_path, [kept, untouched], [touched(kept), new])

    assert record["summary"]["new"] == 1
    assert record["summary"]["compared"] == 1  # key 2 is only in before: not touched, ignored
    assert record["days"][0]["new"] == 1


def test_duplicates_identical_are_used_once_different_are_ambiguous(tmp_path: Path) -> None:
    same, differing, fine = row("1"), row("2"), row("3")
    before = [same, same, differing, {**differing, "status": "Pending"}, fine]
    after = [touched(same), touched(differing), touched(fine), touched(fine, status="X")]

    record = run_compare(tmp_path, before, after)

    # key 1: identical duplicates in before -> compared; key 2: different in before -> ambiguous;
    # key 3: different rows in after -> ambiguous.
    assert record["summary"]["ambiguous"] == 2
    assert record["summary"]["compared"] == 1


@pytest.mark.parametrize(
    ("created", "label"),
    [
        ("2026-12-04T08:00:00.000", "0d"),  # after the publication day
        ("2026-12-03T00:00:01.000", "0d"),
        ("2026-12-02T23:59:59.000", "1d"),
        ("2026-12-01T12:00:00.000", "2d"),
        ("2026-11-30T23:59:55.000", "3-7d"),
        ("2026-11-26T00:00:00.000", "3-7d"),
        ("2026-11-25T00:00:00.000", "8-30d"),
        ("2026-11-03T00:00:00.000", "8-30d"),
        ("2026-11-02T00:00:00.000", "31-60d"),
        ("2026-10-04T00:00:00.000", "31-60d"),
        ("2026-10-03T00:00:00.000", "61-365d"),
        ("2025-12-03T00:00:00.000", "61-365d"),
        ("2025-12-02T00:00:00.000", ">365d"),
    ],
)
def test_age_relative_to_the_publication_day(tmp_path: Path, created: str, label: str) -> None:
    before = row("1", created=created)

    record = run_compare(tmp_path, [before], [touched(before, status="Closed")])

    [day] = record["days"]
    assert day["publication_day"] == "2026-12-03"
    buckets = {name: b["changed"] for name, b in day["age_buckets"].items() if b["changed"]}
    assert buckets == {label: 1}


def test_missing_created_date_and_missing_updated_at(tmp_path: Path) -> None:
    no_created = row("1", created=None)
    no_updated = row("2")
    after = [touched(no_created, status="Closed"), {**touched(no_updated), ":updated_at": None}]
    after[1] = {name: value for name, value in after[1].items() if value is not None}

    record = run_compare(tmp_path, [no_created, no_updated], after)

    assert record["summary"]["missing_updated_at"] == 1
    [day] = record["days"]
    assert day["missing_created_date"] == {"compared": 1, "changed": 1, "changed_share": 1.0}
    assert all(b["compared"] == 0 for b in day["age_buckets"].values())


def test_rows_are_grouped_by_publication_day(tmp_path: Path) -> None:
    first, second = row("1"), row("2")
    after = [
        touched(first, status="Closed"),
        {**touched(second), ":updated_at": "2026-12-04T23:59:59.999Z"},
    ]

    record = run_compare(tmp_path, [first, second], after)

    assert [(d["publication_day"], d["compared"], d["changed"]) for d in record["days"]] == [
        ("2026-12-03", 1, 1),
        ("2026-12-04", 1, 0),
    ]


def test_before_is_streamed_and_only_wanted_rows_are_kept(tmp_path: Path) -> None:
    path = write_jsonl(tmp_path / "before.jsonl", [row(str(n)) for n in range(1, 101)])
    stats = FileStats(str(path), path.stat().st_size)

    rows, ambiguous = stream_before(path, stats, {"7", "42"})

    assert sorted(rows) == ["42", "7"]
    assert ambiguous == set()
    assert stats.rows == 100


def test_main_writes_json_with_provenance_and_prints_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [row("1"), row("2", created="2025-01-01T00:00:00.000")]
    before_path = write_jsonl(tmp_path / "before.jsonl", rows)
    after_path = write_jsonl(
        tmp_path / "after.jsonl",
        [touched(rows[0], status="Closed"), touched(rows[1], intersection_street_2="X")],
    )
    out = tmp_path / "compare" / "out.json"

    code = main(
        [
            "--before",
            str(before_path),
            "--after",
            str(after_path),
            "--output",
            str(out),
            "--ignore-field",
            "intersection_street_2",
        ]
    )

    assert code == 0
    record = json.loads(out.read_text(encoding="utf-8"))
    assert list(record) == [
        "schema_version",
        "inputs",
        "ignored_fields",
        "system_fields",
        "summary",
        "field_changes",
        "days",
    ]
    assert record["schema_version"] == 1
    assert record["inputs"]["after"] == {
        "path": str(after_path),
        "size_bytes": after_path.stat().st_size,
        "rows": 2,
        "sha256": hashlib.sha256(after_path.read_bytes()).hexdigest(),
    }
    assert (
        record["inputs"]["before"]["sha256"] == hashlib.sha256(before_path.read_bytes()).hexdigest()
    )
    assert record["system_fields"] == [":created_at", ":id", ":updated_at", ":version"]
    assert record["summary"] == {
        "after_rows": 2,
        "after_keys": 2,
        "compared": 2,
        "changed": 1,
        "unchanged": 1,
        "new": 0,
        "ambiguous": 0,
        "missing_updated_at": 0,
    }
    [day] = record["days"]
    assert list(day) == [
        "publication_day",
        "compared",
        "changed",
        "unchanged",
        "new",
        "changed_share",
        "age_buckets",
        "missing_created_date",
    ]
    assert list(day["age_buckets"]) == list(AGE_LABELS)
    assert day["age_buckets"]["8-30d"] == {"compared": 1, "changed": 1, "changed_share": 1.0}
    assert day["age_buckets"][">365d"] == {"compared": 1, "changed": 0, "changed_share": 0.0}
    assert day["age_buckets"]["0d"] == {"compared": 0, "changed": 0, "changed_share": None}

    table = capsys.readouterr().out
    assert "ignored fields: intersection_street_2" in table
    assert "publication day 2026-12-03:" in table
    assert "intersection_street_2  1     ignored" in table
    assert all(line == line.rstrip() for line in table.splitlines())


def test_invalid_json_line_exits_1(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    before = write_jsonl(tmp_path / "before.jsonl", [row("1")])
    after = tmp_path / "after.jsonl"
    after.write_text(json.dumps(touched(row("1"))) + "\n{not json\n", encoding="utf-8")
    out = tmp_path / "out.json"

    assert main(["--before", str(before), "--after", str(after), "--output", str(out)]) == 1

    assert "line 2 is not valid JSON" in caplog.text
    assert not out.exists()


@pytest.mark.parametrize(
    "extra", [["--ignore-field", ":version"], []], ids=["system field ignored", "missing file"]
)
def test_usage_errors_exit_2(tmp_path: Path, extra: list[str]) -> None:
    before = write_jsonl(tmp_path / "before.jsonl", [row("1")])
    after = tmp_path / ("after.jsonl" if extra else "missing.jsonl")
    if extra:
        write_jsonl(after, [touched(row("1"))])

    with pytest.raises(SystemExit) as excinfo:
        main(
            ["--before", str(before), "--after", str(after), "--output", str(tmp_path / "o.json")]
            + extra
        )

    assert excinfo.value.code == 2


def snapshot_args(tmp_path: Path, out: Path, *extra: str) -> list[str]:
    before = write_jsonl(tmp_path / "before.jsonl", [row("1")])
    after = write_jsonl(tmp_path / "after.jsonl", [touched(row("1"), status="Closed")])
    return ["--before", str(before), "--after", str(after), "--output", str(out), *extra]


def test_existing_output_exits_2_before_reading_the_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def no_compare(*args: object) -> None:
        raise AssertionError("the inputs must not be read")

    monkeypatch.setattr(compare_snapshots, "compare", no_compare)
    out = tmp_path / "out.json"
    out.write_bytes(b"earlier result\n")

    assert main(snapshot_args(tmp_path, out)) == 2

    assert out.read_bytes() == b"earlier result\n"
    assert "--overwrite" in caplog.text


def test_overwrite_replaces_an_existing_output(tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    out.write_bytes(b"earlier result\n")

    assert main(snapshot_args(tmp_path, out, "--overwrite")) == 0

    assert json.loads(out.read_text(encoding="utf-8"))["schema_version"] == 1


def test_output_created_during_the_run_is_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    out = tmp_path / "out.json"

    def compare_then_create_output(*args: Any) -> dict:
        record = compare(*args)
        out.write_bytes(b"written meanwhile\n")
        return record

    monkeypatch.setattr(compare_snapshots, "compare", compare_then_create_output)

    assert main(snapshot_args(tmp_path, out)) == 1

    assert out.read_bytes() == b"written meanwhile\n"
    assert list(tmp_path.glob(".out.json.*.tmp")) == []
    assert "Could not write" in caplog.text
