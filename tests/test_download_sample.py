"""Tests for the pure parts of the sample download script (no network)."""

import io
import json
from datetime import date
from pathlib import Path

from ingestion.download_sample import created_date_filter, default_out_path, write_rows


def test_default_out_path_follows_arguments() -> None:
    assert default_out_path("erm2-nwe9", date(2026, 1, 1), date(2026, 2, 1)) == Path(
        "data/sample/erm2-nwe9_2026-01-01_2026-02-01.jsonl"
    )


def test_created_date_filter_is_half_open() -> None:
    assert created_date_filter(date(2026, 1, 1), date(2026, 2, 1)) == (
        "created_date >= '2026-01-01T00:00:00' AND created_date < '2026-02-01T00:00:00'"
    )


def test_write_rows_writes_json_lines() -> None:
    pages = [[{"unique_key": "1", ":updated_at": "x"}, {"unique_key": "2"}], [{"unique_key": "3"}]]
    out = io.StringIO()

    stats = write_rows(pages, out)

    lines = out.getvalue().splitlines()
    assert [json.loads(line)["unique_key"] for line in lines] == ["1", "2", "3"]
    assert stats.rows == 3
    assert stats.duplicated_keys == 0


def test_write_rows_counts_duplicated_keys() -> None:
    # A publication during paging can shift rows between pages: "2" appears twice, "3" three times.
    pages = [
        [{"unique_key": "1"}, {"unique_key": "2"}],
        [{"unique_key": "2"}, {"unique_key": "3"}],
        [{"unique_key": "3"}, {"unique_key": "3"}],
    ]

    stats = write_rows(pages, io.StringIO())

    assert stats.rows == 6
    assert stats.duplicated_keys == 2
