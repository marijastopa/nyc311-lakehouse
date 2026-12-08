"""Tests for writing records and the shared text formatting in ingestion.output."""

import errno
import json
from pathlib import Path

import pytest

from ingestion import output
from ingestion.output import aligned, write_record

RECORD = {"schema_version": 1, "value": "ü"}
EARLIER = b"earlier result\n"


def test_aligned_pads_columns_to_the_widest_cell() -> None:
    rows = [["day", "rows"], ["2026-12-01", "7"], ["x", "12345"]]
    assert aligned(rows) == [
        "day         rows",
        "2026-12-01  7",
        "x           12345",
    ]


def test_aligned_leaves_no_trailing_spaces() -> None:
    rows = [["a", ""], ["bbb", "c"]]
    lines = aligned(rows)
    assert lines == ["a", "bbb  c"]
    assert all(line == line.rstrip() for line in lines)


def test_aligned_prefixes_every_row_with_the_indent() -> None:
    assert aligned([["k", "v"], ["key", "value"]], indent="  ") == [
        "  k    v",
        "  key  value",
    ]


def test_write_record_writes_a_new_path(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "out.json"

    write_record(RECORD, path)

    assert json.loads(path.read_text(encoding="utf-8")) == RECORD
    assert list(path.parent.iterdir()) == [path]


def test_write_record_refuses_an_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "out.json"
    path.write_bytes(EARLIER)

    with pytest.raises(FileExistsError) as excinfo:
        write_record(RECORD, path)

    assert excinfo.value.filename == str(path)
    assert path.read_bytes() == EARLIER
    assert list(tmp_path.iterdir()) == [path]


def test_write_record_replaces_an_existing_file_with_overwrite(tmp_path: Path) -> None:
    path = tmp_path / "out.json"
    path.write_bytes(EARLIER)

    write_record(RECORD, path, overwrite=True)

    assert json.loads(path.read_text(encoding="utf-8")) == RECORD
    assert list(tmp_path.iterdir()) == [path]


def test_write_record_does_not_fall_back_when_link_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(output.os, "link", fail)
    path = tmp_path / "out.json"

    with pytest.raises(OSError, match="without the risk of replacing a file") as excinfo:
        write_record(RECORD, path)

    assert not isinstance(excinfo.value, FileExistsError)
    assert list(tmp_path.iterdir()) == []
