"""Tests for the sample download script. All HTTP traffic goes through httpx.MockTransport."""

import io
import json
import logging
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import pytest

from ingestion.download_sample import (
    created_date_filter,
    default_out_path,
    download,
    fetch_count,
    main,
    write_rows,
)
from ingestion.soda import APP_TOKEN_ENV, Row, SodaClient, UnexpectedResponseError

DUMMY_APP_KEY = "dummy-value-for-tests"
DATASET = "abcd-1234"
START = date(2026, 1, 1)
END = date(2026, 2, 1)
PAGE_SIZE = 2

Handler = Callable[[httpx.Request], httpx.Response]


def make_client(handler: Handler) -> SodaClient:
    """Client on a mock transport whose retries do not sleep."""
    return SodaClient(DUMMY_APP_KEY, transport=httpx.MockTransport(handler), sleep=lambda _: None)


def make_rows(n: int) -> list[Row]:
    return [
        {"unique_key": str(i), ":updated_at": "2026-12-01T02:31:00.000Z"} for i in range(1, n + 1)
    ]


def query_text(request: httpx.Request) -> str:
    return json.loads(request.content)["query"]


def is_count(request: httpx.Request) -> bool:
    return "count(*)" in query_text(request)


def page_number(request: httpx.Request) -> int:
    return json.loads(request.content)["page"]["pageNumber"]


def part_of(out: Path) -> Path:
    return out.with_name(out.name + ".part")


def error_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


class FakeApi:
    """Serves rows page by page for the SELECT query and a row count for count(*).

    Routes by query text and records every request, so tests can check what was asked.
    """

    def __init__(self, rows: list[Row], count: int | None = None) -> None:
        self.rows = rows
        self.count = len(rows) if count is None else count
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if is_count(request):
            return httpx.Response(200, json=[{"row_count": str(self.count)}])
        page = json.loads(request.content)["page"]
        first = (page["pageNumber"] - 1) * page["pageSize"]
        return httpx.Response(200, json=self.rows[first : first + page["pageSize"]])


def run_download(handler: Handler, out: Path) -> int:
    with make_client(handler) as client:
        return download(client, DATASET, START, END, PAGE_SIZE, out)


def no_client() -> SodaClient:
    raise AssertionError("main() must not create a client here")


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


def count_response(rows: list[Row]) -> Handler:
    return lambda request: httpx.Response(200, json=rows)


def test_fetch_count_accepts_digit_string() -> None:
    with make_client(count_response([{"row_count": "12"}])) as client:
        assert fetch_count(client, DATASET, "true") == 12


@pytest.mark.parametrize(
    "rows",
    [
        [{"row_count": "-1"}],
        [{"row_count": " 12 "}],
        [{"row_count": "1_000"}],
        [],
        [{}],
    ],
)
def test_fetch_count_rejects_unexpected_response(rows: list[Row]) -> None:
    with make_client(count_response(rows)) as client, pytest.raises(UnexpectedResponseError):
        fetch_count(client, DATASET, "true")


def test_download_success_writes_verified_file(tmp_path: Path) -> None:
    rows = make_rows(5)
    out = tmp_path / "nested" / "sample.jsonl"

    assert run_download(FakeApi(rows), out) == 0

    assert [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] == rows
    assert not part_of(out).exists()


def test_download_count_mismatch_keeps_part(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    out = tmp_path / "sample.jsonl"

    assert run_download(FakeApi(make_rows(5), count=6), out) == 1

    assert len(part_of(out).read_text(encoding="utf-8").splitlines()) == 5
    assert not out.exists()
    assert "Row count mismatch: wrote 5, expected 6" in error_messages(caplog)


def test_download_duplicate_keys_keeps_part(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rows = make_rows(4) + [make_rows(2)[1]]  # "2" twice; count(*) agrees with the 5 rows
    out = tmp_path / "sample.jsonl"

    assert run_download(FakeApi(rows), out) == 1

    assert part_of(out).exists()
    assert not out.exists()
    assert "1 unique_key values occur more than once" in error_messages(caplog)


def test_download_http_error_on_page_2_deletes_part(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = FakeApi(make_rows(5))

    def handler(request: httpx.Request) -> httpx.Response:
        if not is_count(request) and page_number(request) == 2:
            return httpx.Response(400, json={"message": "bad query"})
        return api(request)

    out = tmp_path / "sample.jsonl"

    assert run_download(handler, out) == 1

    assert not part_of(out).exists()
    assert not out.exists()
    [message] = error_messages(caplog)
    assert message == "Download failed: HTTPStatusError: HTTP 400 from dataset abcd-1234: bad query"
    assert "\n" not in message
    assert not any(is_count(request) for request in api.requests)


def test_download_interrupted_deletes_part_and_reraises(tmp_path: Path) -> None:
    out = tmp_path / "sample.jsonl"
    api = FakeApi(make_rows(5))
    part_existed_when_interrupted = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal part_existed_when_interrupted
        if page_number(request) == 2:
            part_existed_when_interrupted = part_of(out).exists()
            raise KeyboardInterrupt
        return api(request)

    with pytest.raises(KeyboardInterrupt):
        run_download(handler, out)

    assert part_existed_when_interrupted
    assert not part_of(out).exists()
    assert not out.exists()


def test_download_interrupted_during_count_keeps_part_and_reraises(tmp_path: Path) -> None:
    api = FakeApi(make_rows(5))

    def handler(request: httpx.Request) -> httpx.Response:
        if is_count(request):
            raise KeyboardInterrupt
        return api(request)

    out = tmp_path / "sample.jsonl"

    with pytest.raises(KeyboardInterrupt):
        run_download(handler, out)

    assert len(part_of(out).read_text(encoding="utf-8").splitlines()) == 5
    assert not out.exists()


def test_download_failure_leaves_existing_out_untouched(tmp_path: Path) -> None:
    out = tmp_path / "sample.jsonl"
    out.write_text("old\n", encoding="utf-8")

    assert run_download(FakeApi(make_rows(5), count=6), out) == 1

    assert out.read_text(encoding="utf-8") == "old\n"


def test_download_unwritable_parent_fails_cleanly(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a regular file where the output directory should be\n", encoding="utf-8")
    out = blocker / "sample.jsonl"

    assert run_download(FakeApi(make_rows(5)), out) == 1

    [message] = error_messages(caplog)
    assert message.startswith("Download failed:")
    assert not part_of(out).exists()


def test_download_count_query_failure_keeps_part(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = FakeApi(make_rows(5))

    def handler(request: httpx.Request) -> httpx.Response:
        if is_count(request):
            return httpx.Response(500)  # retried until the attempts run out
        return api(request)

    out = tmp_path / "sample.jsonl"

    assert run_download(handler, out) == 1

    assert len(part_of(out).read_text(encoding="utf-8").splitlines()) == 5
    assert not out.exists()
    [message] = error_messages(caplog)
    assert message.startswith("Download could not be verified: count(*) failed: HTTPStatusError")


def test_download_row_without_unique_key_deletes_part(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rows = make_rows(5)
    rows[2] = {"descriptor": "no key"}  # row 3, on page 2
    out = tmp_path / "sample.jsonl"

    assert run_download(FakeApi(rows), out) == 1

    assert not part_of(out).exists()
    assert not out.exists()
    [message] = error_messages(caplog)
    assert "MissingUniqueKeyError: Row 3 (page 2) has no unique_key" in message


def test_download_zero_rows_warns_and_succeeds(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    out = tmp_path / "sample.jsonl"

    assert run_download(FakeApi([]), out) == 0

    assert out.read_text(encoding="utf-8") == ""
    assert not part_of(out).exists()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert "No rows matched the filter; check the dataset ID and dates" in warnings


def test_main_wires_arguments_into_queries(tmp_path: Path) -> None:
    api = FakeApi(make_rows(3))
    out = tmp_path / "sample.jsonl"
    argv = [
        "--dataset",
        DATASET,
        "--start",
        "2026-03-01",
        "--end",
        "2026-03-02",
        "--page-size",
        "2",
        "--out",
        str(out),
    ]

    assert main(argv, client_factory=lambda: make_client(api)) == 0

    assert len(out.read_text(encoding="utf-8").splitlines()) == 3
    where = created_date_filter(date(2026, 3, 1), date(2026, 3, 2))
    select = f"SELECT * WHERE {where} ORDER BY unique_key"
    assert [query_text(request) for request in api.requests] == [
        select,
        select,
        f"SELECT count(*) AS row_count WHERE {where}",
    ]
    assert {request.url.path for request in api.requests} == {f"/api/v3/views/{DATASET}/query.json"}


def test_main_missing_token_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(APP_TOKEN_ENV, raising=False)

    assert main(["--out", str(tmp_path / "sample.jsonl")]) == 2

    assert list(tmp_path.iterdir()) == []
    [message] = error_messages(caplog)
    assert APP_TOKEN_ENV in message


def test_main_rejects_start_not_before_end() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--start", "2026-02-01", "--end", "2026-01-01"], client_factory=no_client)

    assert excinfo.value.code == 2


def test_main_rejects_page_size_below_one(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--page-size", "0"], client_factory=no_client)

    assert excinfo.value.code == 2
    assert "must be at least 1, got 0" in capsys.readouterr().err


def test_main_rejects_invalid_dataset_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The ID becomes part of the default output path, so "../etc" must never get that far.
    with pytest.raises(SystemExit) as excinfo:
        main(["--dataset", "../etc", "--out", str(tmp_path / "x.jsonl")], client_factory=no_client)

    assert excinfo.value.code == 2
    assert "Invalid dataset ID '../etc'" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []
