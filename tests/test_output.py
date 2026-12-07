"""Tests for the shared text formatting in ingestion.output."""

from ingestion.output import aligned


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
