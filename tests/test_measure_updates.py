"""Tests for the update batch measurement. All HTTP traffic goes through httpx.MockTransport."""

import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from ingestion.measure_updates import (
    AGE_BUCKETS,
    Settings,
    age_bucket_conditions,
    main,
    measure_day,
    size_classes,
)
from ingestion.soda import APP_TOKEN_ENV, SodaClient

DUMMY_APP_KEY = "dummy-value-for-tests"
DATASET = "erm2-nwe9"
DAY = "2026-12-02"
RUN_START = datetime(2026, 12, 4, 10, 15, 0, 123000, tzinfo=UTC)
TAG = "20261204t101500z"
SECONDS_PER_REQUEST = 0.5
LABELS = [label for label, _, _ in AGE_BUCKETS]

CURRENT = {
    "X-SODA2-Secondary": "pg.pg13-a-fedramp-prod",
    "X-SODA2-Cached": "false",
    "X-SODA2-Data-Out-Of-Date": "[]",
}
STALE = {**CURRENT, "X-SODA2-Secondary": "pg.pg14-c-fedramp-prod"}
STALE["X-SODA2-Data-Out-Of-Date"] = '["erm2-nwe9"]'
UNKNOWN = {"X-SODA2-Secondary": "pg.pg13-a-fedramp-prod"}  # no out-of-date header

BATCHES = [
    ("2026-12-02T02:32:44.527Z", "100"),
    ("2026-12-02T02:45:34.776Z", "3"),
    ("2026-12-02T02:45:35.428Z", "2"),
]
NEW = [("2026-12-02T02:32:44.527Z", "10"), ("2026-12-02T02:45:34.776Z", "3")]  # 13 new rows
TOTAL = "105"
# Per bucket 0d, 1d, 2d, 3-7d, 8-30d, 31-60d, 61-365d, >365d
BUCKETS = ["1", "4", "10", "10", "20", "30", "25", "4"]  # sum 104: 1 row without created_date
NEW_BUCKETS = ["0", "2", "8", "1", "0", "0", "0", "1"]  # sum 12: 1 new row without created_date
OLDEST = "2019-03-01T08:15:00.000"
OLDEST_NEW = "2025-11-30T10:00:00.000"

Reply = Callable[[httpx.Request], httpx.Response]
NO_SECONDARIES_FOR_ALL = "soql.query-coordinator.no-secondaries-for-all-datasets"
NO_SECONDARIES_FOR_ONE = "soql.query-coordinator.no-secondaries-for-dataset"
QUERY_KEYS = [
    "q1",
    "q2",
    "q3",
    *(f"q4_{i}" for i in range(1, len(AGE_BUCKETS) + 1)),
    "q5",
    *(f"q6_{i}" for i in range(1, len(AGE_BUCKETS) + 1)),
    "q7",
]
KEY_PATTERN = re.compile(r"_(\d{8})_(q\d(?:_\d)?)_a(\d+)\b")


class FakeMonotonic:
    """A monotonic clock that the fake API advances on every request."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def __call__(self) -> float:
        return self.seconds


def query_text(request: httpx.Request) -> str:
    return json.loads(request.content)["query"]


def aliases(query: str) -> list[str]:
    return re.findall(r"\bAS (\w+)", query)


def key_of(request: httpx.Request) -> tuple[str, str, int]:
    match = KEY_PATTERN.search(query_text(request))
    assert match, query_text(request)
    return match.group(1), match.group(2), int(match.group(3))


def reply(rows: Callable[[list[str]], list[dict[str, Any]]], headers: dict[str, str]) -> Reply:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=rows(aliases(query_text(request))), headers=headers)

    return handler


def value_reply(value: str) -> Reply:
    return reply(lambda a: [{a[0]: value}], CURRENT)


def error_reply(code: str) -> Reply:
    """An HTTP 400 as SODA3 sends it: a JSON error body and no backend-copy headers."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = {"code": code, "message": "No secondaries available"}
        return httpx.Response(400, json=body, headers={"X-Socrata-RequestId": "req-1"})

    return handler


def default_reply(request: httpx.Request) -> httpx.Response:
    _, key, _ = key_of(request)
    if key == "q1":
        handler = value_reply(TOTAL)
    elif key == "q2":
        handler = reply(lambda a: [{a[0]: t, a[1]: n} for t, n in BATCHES], CURRENT)
    elif key == "q3":
        handler = reply(lambda a: [{a[0]: t, a[1]: n} for t, n in NEW], CURRENT)
    elif key.startswith("q4_"):
        handler = value_reply(BUCKETS[int(key.split("_")[1]) - 1])
    elif key == "q5":
        handler = value_reply(OLDEST)
    elif key.startswith("q6_"):
        handler = value_reply(NEW_BUCKETS[int(key.split("_")[1]) - 1])
    else:
        handler = value_reply(OLDEST_NEW)
    return handler(request)


class FakeApi:
    """Answers every query from the default data unless a test scripts a reply.

    scripted maps a query key (q1, q2, q3, q4_1 ... q4_8, q5, q6_1 ... q6_8, q7) either to a
    reply for every attempt or to a dict of attempt number -> reply. Every request advances
    the fake monotonic clock by SECONDS_PER_REQUEST.
    """

    def __init__(self, scripted: dict[str, Reply | dict[int, Reply]] | None = None) -> None:
        self.scripted = scripted or {}
        self.requests: list[httpx.Request] = []
        self.monotonic = FakeMonotonic()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.monotonic.seconds += SECONDS_PER_REQUEST
        _, key, attempt = key_of(request)
        script = self.scripted.get(key)
        if isinstance(script, dict):
            return script.get(attempt, default_reply)(request)
        if script is not None:
            return script(request)
        return default_reply(request)


def no_client() -> SodaClient:
    raise AssertionError("no client expected")


def make_client(api: FakeApi) -> SodaClient:
    return SodaClient(DUMMY_APP_KEY, transport=httpx.MockTransport(api), sleep=lambda _: None)


def run(out: Path, api: FakeApi, *args: str, start: str = DAY, end: str = DAY) -> int:
    return main(
        ["--start", start, "--end", end, "--output", str(out), *args],
        client_factory=lambda: make_client(api),
        clock=lambda: RUN_START,
        monotonic=api.monotonic,
    )


def load(out: Path) -> dict[str, Any]:
    return json.loads(out.read_text(encoding="utf-8"))


def query_named(day: dict[str, Any], name: str) -> dict[str, Any]:
    return next(q for q in day["queries"] if q["name"] == name)


def test_age_bucket_conditions_for_the_example_day() -> None:
    assert age_bucket_conditions(date(2026, 12, 2)) == [
        ("0d", "created_date >= '2026-12-02T00:00:00'"),
        ("1d", "created_date >= '2026-12-01T00:00:00' AND created_date < '2026-12-02T00:00:00'"),
        ("2d", "created_date >= '2026-11-30T00:00:00' AND created_date < '2026-12-01T00:00:00'"),
        ("3-7d", "created_date >= '2026-11-25T00:00:00' AND created_date < '2026-11-30T00:00:00'"),
        (
            "8-30d",
            "created_date >= '2026-11-02T00:00:00' AND created_date < '2026-11-25T00:00:00'",
        ),
        (
            "31-60d",
            "created_date >= '2026-10-03T00:00:00' AND created_date < '2026-11-02T00:00:00'",
        ),
        (
            "61-365d",
            "created_date >= '2025-12-02T00:00:00' AND created_date < '2026-10-03T00:00:00'",
        ),
        (">365d", "created_date < '2025-12-02T00:00:00'"),
    ]


def test_age_buckets_count_days_not_calendar_years() -> None:
    # 2028 is a leap year: 365 days before 2028-03-01 is 2027-03-02, not 2027-03-01.
    conditions = dict(age_bucket_conditions(date(2028, 3, 1)))
    assert conditions[">365d"] == "created_date < '2027-03-02T00:00:00'"
    assert conditions["1d"] == (
        "created_date >= '2028-02-29T00:00:00' AND created_date < '2028-03-01T00:00:00'"
    )
    assert conditions["2d"] == (
        "created_date >= '2028-02-28T00:00:00' AND created_date < '2028-02-29T00:00:00'"
    )


def test_size_classes_boundaries() -> None:
    sizes = [1, 1, 2, 10, 11, 100, 101, 1_000, 1_001, 10_000, 10_001, 100_000, 100_001, 531_552]
    assert size_classes(sizes) == {
        "1": 2,
        "2-10": 2,
        "11-100": 2,
        "101-1000": 2,
        "1001-10000": 2,
        "10001-100000": 2,
        ">100000": 2,
    }


def test_queries_for_the_example_day(tmp_path: Path) -> None:
    api = FakeApi()

    assert run(tmp_path / "out.json", api) == 0

    sent = {key_of(r)[1]: query_text(r) for r in api.requests}
    window = (
        ":updated_at >= '2026-12-02T00:00:00.000Z' AND :updated_at < '2026-12-03T00:00:00.000Z'"
    )
    created = (
        ":created_at >= '2026-12-02T00:00:00.000Z' AND :created_at < '2026-12-03T00:00:00.000Z'"
    )
    a = f"{TAG}_20261202"
    assert sent["q1"] == f"SELECT count(*) AS n_{a}_q1_a1 WHERE {window}"
    assert sent["q2"] == (
        f"SELECT :updated_at AS t_{a}_q2_a1, count(*) AS n_{a}_q2_a1 WHERE {window} "
        "GROUP BY :updated_at ORDER BY :updated_at"
    )
    assert sent["q3"] == (
        f"SELECT :updated_at AS t_{a}_q3_a1, count(*) AS n_{a}_q3_a1 WHERE {window} AND {created} "
        "GROUP BY :updated_at ORDER BY :updated_at"
    )
    assert sent["q4_1"] == (
        f"SELECT count(*) AS n_{a}_q4_1_a1 WHERE {window} AND created_date >= '2026-12-02T00:00:00'"
    )
    assert sent["q4_8"] == (
        f"SELECT count(*) AS n_{a}_q4_8_a1 WHERE {window} AND created_date < '2025-12-02T00:00:00'"
    )
    assert sent["q5"] == f"SELECT min(created_date) AS m_{a}_q5_a1 WHERE {window}"
    assert sent["q6_3"] == (
        f"SELECT count(*) AS n_{a}_q6_3_a1 WHERE {window} AND {created} "
        "AND created_date >= '2026-11-30T00:00:00' AND created_date < '2026-12-01T00:00:00'"
    )
    assert sent["q7"] == f"SELECT min(created_date) AS m_{a}_q7_a1 WHERE {window} AND {created}"
    assert len(api.requests) == 21  # Q1, Q2, Q3, eight Q4 buckets, Q5, eight Q6 buckets, Q7


def test_full_run_writes_json_and_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "updates" / "out.json"

    assert run(out, FakeApi(), "--revision", "abc123") == 0

    record = load(out)
    assert list(record) == [
        "schema_version",
        "dataset_id",
        "revision",
        "started_at",
        "finished_at",
        "start",
        "end",
        "settings",
        "days",
    ]
    assert record["schema_version"] == 2
    assert record["dataset_id"] == DATASET
    assert record["revision"] == "abc123"
    assert record["started_at"] == "2026-12-04T10:15:00.123Z"
    assert (record["start"], record["end"]) == (DAY, DAY)
    assert record["settings"] == {"max_attempts": 10, "batch_page_size": 10_000}

    [day] = record["days"]
    assert list(day) == [
        "day",
        "day_complete",
        "window",
        "total_rows",
        "batch_count",
        "batch_size_classes",
        "batch_size_stats",
        "batches",
        "new_rows",
        "earlier_rows",
        "age_buckets",
        "missing_created_date",
        "oldest_created_date",
        "new_age_buckets",
        "new_missing_created_date",
        "oldest_new_created_date",
        "checks",
        "queries",
    ]
    assert day["day"] == DAY
    assert day["day_complete"] is True
    assert day["window"] == {"from": "2026-12-02T00:00:00.000Z", "to": "2026-12-03T00:00:00.000Z"}
    assert day["total_rows"] == 105
    assert day["batch_count"] == 3
    assert day["batch_size_classes"]["2-10"] == 2
    assert day["batch_size_classes"]["11-100"] == 1
    assert day["batch_size_stats"] == {"min": 2, "median": 3, "max": 100}
    assert day["batches"] == [
        {"updated_at": "2026-12-02T02:32:44.527Z", "rows": 100, "new_rows": 10, "earlier_rows": 90},
        {"updated_at": "2026-12-02T02:45:34.776Z", "rows": 3, "new_rows": 3, "earlier_rows": 0},
        {"updated_at": "2026-12-02T02:45:35.428Z", "rows": 2, "new_rows": 0, "earlier_rows": 2},
    ]
    assert (day["new_rows"], day["earlier_rows"]) == (13, 92)
    assert day["age_buckets"] == dict(zip(LABELS, map(int, BUCKETS), strict=True))
    assert list(day["age_buckets"]) == LABELS
    assert day["missing_created_date"] == 1
    assert day["oldest_created_date"] == OLDEST
    assert day["new_age_buckets"] == dict(zip(LABELS, map(int, NEW_BUCKETS), strict=True))
    assert day["new_missing_created_date"] == 1
    assert day["oldest_new_created_date"] == OLDEST_NEW
    assert day["checks"] == {
        "batches_sum_equals_total": True,
        "new_within_batches": True,
        "age_buckets_within_total": True,
        "new_age_buckets_within_new": True,
        "new_age_buckets_within_age_buckets": True,
    }
    q1 = query_named(day, "q1_total")
    assert list(q1) == ["name", "query", "attempts", "elapsed_seconds", "meta", "rejected"]
    assert q1["elapsed_seconds"] == SECONDS_PER_REQUEST
    assert q1["meta"]["x-soda2-data-out-of-date"] == "[]"
    assert [q["name"] for q in day["queries"]] == [
        "q1_total",
        "q2_batches",
        "q3_new_per_batch",
        *(f"q4_age_{label}" for label in LABELS),
        "q5_oldest_created_date",
        *(f"q6_new_age_{label}" for label in LABELS),
        "q7_oldest_new_created_date",
    ]

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == [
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
    assert lines[1].split() == [
        DAY,
        "yes",
        "105",
        "3",
        "100",
        "13",
        "92",
        OLDEST,
        OLDEST_NEW,
        "yes",
    ]
    ages_at = lines.index(f"{DAY} age by created_date:")
    assert lines[ages_at + 1].split() == ["age", "all", "new"]
    assert lines[ages_at + 2].split() == ["0d", "1", "0"]
    assert lines[ages_at + 4].split() == ["2d", "10", "8"]
    assert lines[ages_at + 9].split() == [">365d", "4", "1"]
    assert lines[ages_at + 10].split() == ["no", "created_date", "1", "1"]
    batches_at = lines.index(f"{DAY} batches:")
    assert lines[batches_at + 2].split() == ["2026-12-02T02:32:44.527Z", "100", "10", "90"]
    assert all(line == line.rstrip() for line in lines)


def test_today_is_measured_but_marked_incomplete(tmp_path: Path) -> None:
    out = tmp_path / "out.json"

    assert run(out, FakeApi(), start="2026-12-03", end="2026-12-04") == 0

    assert [d["day_complete"] for d in load(out)["days"]] == [True, False]


@pytest.mark.parametrize(
    ("start", "end"),
    [("2026-12-03", "2026-12-02"), ("2026-12-04", "2026-12-05")],
    ids=["start after end", "end after today"],
)
def test_invalid_ranges_are_usage_errors(tmp_path: Path, start: str, end: str) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(
            ["--start", start, "--end", end, "--output", str(tmp_path / "out.json")],
            client_factory=no_client,
            clock=lambda: RUN_START,
        )

    assert excinfo.value.code == 2


@pytest.mark.parametrize("rejected_headers", [STALE, UNKNOWN], ids=["stale", "unknown"])
def test_stale_or_unknown_answer_is_rejected_and_retried(
    tmp_path: Path, rejected_headers: dict[str, str]
) -> None:
    # Attempt 1 claims a different total from a copy that is not current; it must not count.
    api = FakeApi({"q1": {1: reply(lambda a: [{a[0]: "999"}], rejected_headers)}})
    out = tmp_path / "out.json"

    assert run(out, api) == 0

    day = load(out)["days"][0]
    assert day["total_rows"] == 105
    q1 = query_named(day, "q1_total")
    assert q1["attempts"] == 2
    assert q1["elapsed_seconds"] == 2 * SECONDS_PER_REQUEST  # covers both attempts
    assert q1["query"].startswith(f"SELECT count(*) AS n_{TAG}_20261202_q1_a2 WHERE ")
    [rejected] = q1["rejected"]
    assert rejected["attempt"] == 1
    assert rejected["state"] == ("stale" if rejected_headers is STALE else "unknown")
    assert rejected["meta"]["x-soda2-secondary"] == rejected_headers["X-SODA2-Secondary"]


def test_no_current_answer_fails_the_query_but_not_the_day(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = FakeApi({"q2": reply(lambda a: [], STALE)})
    out = tmp_path / "out.json"

    assert run(out, api, "--max-attempts", "3") == 1

    day = load(out)["days"][0]
    q2 = query_named(day, "q2_batches")
    assert q2["error"] == "no current answer in 3 attempts"
    assert len(q2["rejected"]) == 3
    assert q2["elapsed_seconds"] == 3 * SECONDS_PER_REQUEST
    assert (day["batches"], day["batch_count"], day["batch_size_classes"]) == (None, None, None)
    # The other metrics of the day are still measured.
    assert day["total_rows"] == 105
    assert day["new_rows"] == 13
    assert day["age_buckets"]["0d"] == 1
    assert day["new_age_buckets"]["2d"] == 8
    assert day["checks"]["batches_sum_equals_total"] is None
    assert day["checks"]["new_within_batches"] is None
    assert day["checks"]["new_age_buckets_within_new"] is True
    assert "q2_batches attempt 3: stale answer rejected" in caplog.text


@pytest.mark.parametrize(
    ("key", "name", "field"),
    [
        ("q5", "q5_oldest_created_date", "oldest_created_date"),
        ("q7", "q7_oldest_new_created_date", "oldest_new_created_date"),
    ],
)
def test_failing_min_query_is_recorded_for_that_query(
    tmp_path: Path, key: str, name: str, field: str
) -> None:
    def bad_request(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": "function not supported"}, headers=CURRENT)

    out = tmp_path / "out.json"

    assert run(out, FakeApi({key: bad_request})) == 1

    day = load(out)["days"][0]
    log = query_named(day, name)
    assert (
        log["error"] == "HTTPStatusError: HTTP 400 from dataset erm2-nwe9: function not supported"
    )
    assert log["meta"]["x-soda2-secondary"] == "pg.pg13-a-fedramp-prod"
    assert log["elapsed_seconds"] == SECONDS_PER_REQUEST
    assert day[field] is None
    assert day["total_rows"] == 105
    assert all(value is True for value in day["checks"].values())


def test_failing_q3_leaves_new_rows_unmeasured(tmp_path: Path) -> None:
    def bad_request(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": "no"}, headers=CURRENT)

    out = tmp_path / "out.json"

    assert run(out, FakeApi({"q3": bad_request})) == 1

    day = load(out)["days"][0]
    assert day["batches"][0] == {
        "updated_at": "2026-12-02T02:32:44.527Z",
        "rows": 100,
        "new_rows": None,
        "earlier_rows": None,
    }
    assert (day["new_rows"], day["earlier_rows"]) == (None, None)
    assert day["new_missing_created_date"] is None
    assert day["new_age_buckets"]["2d"] == 8  # Q6 does not depend on Q3
    assert day["checks"]["new_within_batches"] is None
    assert day["checks"]["new_age_buckets_within_new"] is None
    assert day["checks"]["new_age_buckets_within_age_buckets"] is True
    assert day["checks"]["batches_sum_equals_total"] is True


def test_failing_new_age_bucket_leaves_its_sums_unmeasured(tmp_path: Path) -> None:
    out = tmp_path / "out.json"

    assert run(out, FakeApi({"q6_1": reply(lambda a: [], CURRENT)})) == 1

    day = load(out)["days"][0]
    assert query_named(day, "q6_new_age_0d")["error"].startswith(
        "UnexpectedResponseError: Expected one row"
    )
    assert day["new_age_buckets"]["0d"] is None
    assert day["new_age_buckets"]["1d"] == 2
    assert day["new_missing_created_date"] is None
    assert day["checks"]["new_age_buckets_within_new"] is None
    assert day["checks"]["new_age_buckets_within_age_buckets"] is None


def test_inconsistent_answers_fail_the_checks(tmp_path: Path) -> None:
    scripted: dict[str, Reply | dict[int, Reply]] = {
        "q1": value_reply("200"),
        "q3": reply(lambda a: [{a[0]: "2026-12-02T09:00:00.000Z", a[1]: "1"}], CURRENT),
        "q6_3": value_reply("50"),  # more new rows aged 2d than rows aged 2d in total (10)
    }
    out = tmp_path / "out.json"

    assert run(out, FakeApi(scripted)) == 1

    checks = load(out)["days"][0]["checks"]
    assert checks["batches_sum_equals_total"] is False
    assert checks["new_within_batches"] is False
    assert checks["age_buckets_within_total"] is True
    assert checks["new_age_buckets_within_new"] is False  # 54 new rows by age, 1 by Q3
    assert checks["new_age_buckets_within_age_buckets"] is False


def test_full_batch_page_is_an_error() -> None:
    api = FakeApi()

    with make_client(api) as client:
        day = measure_day(
            client,
            DATASET,
            date(2026, 12, 2),
            TAG,
            Settings(batch_page_size=3),
            complete=True,
            monotonic=api.monotonic,
        )

    assert query_named(day, "q2_batches")["error"] == (
        "UnexpectedResponseError: The page is full (3 groups); groups may be missing"
    )
    assert day["batches"] is None


def test_aliases_are_unique_across_queries_and_attempts(tmp_path: Path) -> None:
    api = FakeApi({"q1": {1: reply(lambda a: [{a[0]: "1"}], STALE)}})

    assert run(tmp_path / "out.json", api, start="2026-12-01", end="2026-12-02") == 0

    all_aliases = [alias for r in api.requests for alias in aliases(query_text(r))]
    assert len(all_aliases) == len(set(all_aliases))


def test_token_never_appears_in_output_or_logs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    def echo_token(request: httpx.Request) -> httpx.Response:
        response = default_reply(request)
        response.headers["X-App-Token"] = request.headers["X-App-Token"]
        return response

    def bad_request(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": "no"}, headers=CURRENT)

    out = tmp_path / "out.json"

    assert run(out, FakeApi({"q1": echo_token, "q5": bad_request})) == 1

    assert DUMMY_APP_KEY not in out.read_text(encoding="utf-8")
    assert DUMMY_APP_KEY not in capsys.readouterr().out
    assert DUMMY_APP_KEY not in caplog.text


def test_missing_token_exits_2_without_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(APP_TOKEN_ENV, raising=False)
    out = tmp_path / "out.json"

    assert main(["--start", DAY, "--end", DAY, "--output", str(out)], clock=lambda: RUN_START) == 2

    assert not out.exists()
    assert APP_TOKEN_ENV in caplog.text


def test_existing_output_exits_2_before_any_api_call(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    out = tmp_path / "out.json"
    out.write_bytes(b"earlier result\n")

    code = main(
        ["--start", DAY, "--end", DAY, "--output", str(out)],
        client_factory=no_client,
        clock=lambda: RUN_START,
    )

    assert code == 2
    assert out.read_bytes() == b"earlier result\n"
    assert "--overwrite" in caplog.text


def test_overwrite_replaces_an_existing_output(tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    out.write_bytes(b"earlier result\n")

    assert run(out, FakeApi(), "--overwrite") == 0

    assert load(out)["schema_version"] == 2


def test_output_created_during_the_run_is_not_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    out = tmp_path / "out.json"
    api = FakeApi()

    def client_after_output_appears() -> SodaClient:
        out.write_bytes(b"written meanwhile\n")
        return make_client(api)

    code = main(
        ["--start", DAY, "--end", DAY, "--output", str(out)],
        client_factory=client_after_output_appears,
        clock=lambda: RUN_START,
        monotonic=api.monotonic,
    )

    assert code == 1
    assert out.read_bytes() == b"written meanwhile\n"
    assert list(tmp_path.iterdir()) == [out]
    assert "Could not write" in caplog.text
    assert DAY in capsys.readouterr().out


def attempts_of(api: FakeApi, key: str) -> list[str]:
    return [query_text(r) for r in api.requests if key_of(r)[1] == key]


@pytest.mark.parametrize("code", [NO_SECONDARIES_FOR_ALL, NO_SECONDARIES_FOR_ONE])
def test_no_secondary_answer_is_rejected_and_retried(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, code: str
) -> None:
    api = FakeApi({"q1": {1: error_reply(code)}})
    out = tmp_path / "out.json"

    assert run(out, api) == 0

    q1 = query_named(load(out)["days"][0], "q1_total")
    assert q1["attempts"] == 2
    assert q1["elapsed_seconds"] == 2 * SECONDS_PER_REQUEST
    assert "error" not in q1
    [rejected] = q1["rejected"]
    assert (rejected["attempt"], rejected["state"]) == (1, "no_secondary")
    assert rejected["meta"]["x-socrata-requestid"] == "req-1"
    first, second = attempts_of(api, "q1")
    assert aliases(first) != aliases(second)
    assert f"q1_total attempt 1: no_secondary answer rejected (code {code})" in caplog.text


def test_other_http_400_still_ends_the_query(tmp_path: Path) -> None:
    api = FakeApi({"q1": error_reply("soql.analyzer.typechecker.type-mismatch")})
    out = tmp_path / "out.json"

    assert run(out, api) == 1

    q1 = query_named(load(out)["days"][0], "q1_total")
    assert q1["attempts"] == 1
    assert q1["rejected"] == []
    assert "soql.analyzer.typechecker.type-mismatch" in q1["error"]


def test_only_no_secondary_answers_use_up_the_attempts(tmp_path: Path) -> None:
    api = FakeApi({"q2": error_reply(NO_SECONDARIES_FOR_ALL)})
    out = tmp_path / "out.json"

    assert run(out, api, "--max-attempts", "3") == 1

    q2 = query_named(load(out)["days"][0], "q2_batches")
    assert q2["error"] == "no current answer in 3 attempts"
    assert q2["attempts"] == 3
    assert [r["state"] for r in q2["rejected"]] == ["no_secondary"] * 3
    assert q2["elapsed_seconds"] == 3 * SECONDS_PER_REQUEST


def test_stale_and_no_secondary_answers_are_rejected_in_order(tmp_path: Path) -> None:
    api = FakeApi(
        {"q1": {1: reply(lambda a: [{a[0]: "999"}], STALE), 2: error_reply(NO_SECONDARIES_FOR_ONE)}}
    )
    out = tmp_path / "out.json"

    assert run(out, api) == 0

    day = load(out)["days"][0]
    q1 = query_named(day, "q1_total")
    assert day["total_rows"] == 105
    assert q1["attempts"] == 3
    assert [(r["attempt"], r["state"]) for r in q1["rejected"]] == [
        (1, "stale"),
        (2, "no_secondary"),
    ]
    assert q1["elapsed_seconds"] == 3 * SECONDS_PER_REQUEST


def test_run_with_a_no_secondary_answer_per_query_writes_version_2(tmp_path: Path) -> None:
    api = FakeApi({key: {1: error_reply(NO_SECONDARIES_FOR_ALL)} for key in QUERY_KEYS})
    out = tmp_path / "out.json"

    assert run(out, api) == 0

    record = load(out)
    assert record["schema_version"] == 2
    [day] = record["days"]
    assert len(day["queries"]) == len(QUERY_KEYS)
    assert all(q["attempts"] == 2 and "error" not in q for q in day["queries"])
    assert all(value is True for value in day["checks"].values())
