"""Tests for the source measurement script. All HTTP traffic goes through httpx.MockTransport."""

import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from ingestion import measure_source
from ingestion.measure_source import SECTIONS, Settings, main, measure_dataset
from ingestion.soda import APP_TOKEN_ENV, SodaClient

DUMMY_APP_KEY = "dummy-value-for-tests"
DATASET = "erm2-nwe9"
RUN_START = datetime(2026, 12, 2, 18, 17, 0, 123000, tzinfo=UTC)
TAG = "20261202t181700z"
FILE_NAME = "2026-12-02T181700Z.json"
LOOKBACK_SINCE = "2026-12-01T12:17:00.123Z"
FRESHNESS = "2026-12-02T02:45:44.355Z"
BATCH_TIME = "2026-12-02T02:32:44.527Z"

# Headers as observed on 2026-12-02 from the current copy.
SODA_HEADERS = {
    "X-SODA2-Secondary": "pg.pg13-a-fedramp-prod",
    "X-SODA2-Cached": "false",
    "X-SODA2-Data-Out-Of-Date": "[]",
    "X-Socrata-RequestId": "abc123",
    "X-Socrata-Region": "aws-us-east-1-fedramp-prod",
    "Last-Modified": "Wed, 02 Dec 2026 18:17:01 GMT",
    "Date": "Wed, 02 Dec 2026 18:17:01 GMT",
}
EXPECTED_META = {name.lower(): value for name, value in SODA_HEADERS.items()}

Reply = Callable[[httpx.Request], httpx.Response]


class FakeClock:
    """Wall and monotonic clock on one timeline, advanced by FakeApi on each request."""

    def __init__(self, start: datetime = RUN_START) -> None:
        self.start = start
        self.seconds = 0.0

    def wall(self) -> datetime:
        return self.start + timedelta(seconds=self.seconds)

    def monotonic(self) -> float:
        return self.seconds


def query_text(request: httpx.Request) -> str:
    return json.loads(request.content)["query"]


def aliases(query: str) -> list[str]:
    return re.findall(r"\bAS (\w+)", query)


def section_of(query: str) -> str:
    if "GROUP BY" in query:
        return "batches"
    if "max(:updated_at)" in query:
        return "freshness"
    return "count"


def dataset_of(request: httpx.Request) -> str:
    return request.url.path.split("/")[4]  # /api/v3/views/{dataset}/query.json


def rows_reply(
    make_rows: Callable[[list[str]], list[dict[str, Any]]], headers: dict[str, str] | None = None
) -> Reply:
    """Reply whose rows are built from the request's own column aliases."""

    def reply(request: httpx.Request) -> httpx.Response:
        rows = make_rows(aliases(query_text(request)))
        return httpx.Response(200, json=rows, headers=SODA_HEADERS if headers is None else headers)

    return reply


def default_reply(request: httpx.Request) -> httpx.Response:
    """A plausible answer from the current copy."""
    section = section_of(query_text(request))
    if section == "freshness":
        return rows_reply(lambda a: [{a[0]: FRESHNESS}])(request)
    if section == "count":
        return rows_reply(lambda a: [{a[0]: "23345678"}])(request)
    return rows_reply(lambda a: [{a[0]: BATCH_TIME, a[1]: "531552"}])(request)


def error_reply(status: int, message: str) -> Reply:
    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"message": message}, headers=SODA_HEADERS)

    return reply


class FakeApi:
    """Answers plausibly unless a test scripts the reply to the n-th call of a section.

    Calls are counted per dataset and section, retries included. Every request advances the
    fake clock by seconds_per_request.
    """

    def __init__(
        self,
        clock: FakeClock,
        scripted: dict[str, dict[int, Reply]] | None = None,
        seconds_per_request: float = 0.5,
    ) -> None:
        self.clock = clock
        self.scripted = scripted or {}
        self.seconds_per_request = seconds_per_request
        self.calls: dict[tuple[str, str], int] = {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.clock.seconds += self.seconds_per_request
        section = section_of(query_text(request))
        key = (dataset_of(request), section)
        self.calls[key] = number = self.calls.get(key, 0) + 1
        return self.scripted.get(section, {}).get(number, default_reply)(request)


def make_client(api: FakeApi) -> SodaClient:
    return SodaClient(DUMMY_APP_KEY, transport=httpx.MockTransport(api), sleep=lambda _: None)


def run(out_dir: Path, clock: FakeClock, api: FakeApi, *args: str) -> int:
    return main(
        ["--out-dir", str(out_dir), *args],
        client_factory=lambda: make_client(api),
        clock=clock.wall,
        monotonic=clock.monotonic,
    )


def load(out_dir: Path, dataset: str = DATASET) -> dict[str, Any]:
    path = out_dir / dataset / "2026" / "12" / FILE_NAME
    return json.loads(path.read_text(encoding="utf-8"))


def files_under(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


ONE_DATASET = ("--dataset", DATASET)


def test_writes_one_file_per_dataset_at_expected_paths(tmp_path: Path) -> None:
    clock = FakeClock()

    assert run(tmp_path, clock, FakeApi(clock)) == 0

    assert files_under(tmp_path) == [
        f"76ig-c548/2026/12/{FILE_NAME}",
        f"erm2-nwe9/2026/12/{FILE_NAME}",
    ]
    first, second = load(tmp_path, "erm2-nwe9"), load(tmp_path, "76ig-c548")
    assert list(first) == [
        "schema_version",
        "dataset_id",
        "revision",
        "started_at",
        "finished_at",
        "lookback_since",
        "settings",
        *SECTIONS,
    ]
    assert first["schema_version"] == 1
    assert first["dataset_id"] == "erm2-nwe9"
    assert second["dataset_id"] == "76ig-c548"
    assert first["revision"] is None
    assert first["started_at"] == second["started_at"] == "2026-12-02T18:17:00.123Z"
    assert first["lookback_since"] == LOOKBACK_SINCE
    assert (
        first["settings"]
        == second["settings"]
        == {
            "freshness_samples": 10,
            "count_samples": 2,
            "batch_samples": 10,
            "lookback_hours": 30,
            "max_minutes": 10,
            "batch_page_size": 10_000,
        }
    )
    assert [len(first[section]["samples"]) for section in SECTIONS] == [10, 2, 10]
    # 22 requests of 0.5 s each for the first dataset
    assert first["finished_at"] == "2026-12-02T18:17:11.123Z"


def test_revision_is_stored_and_changes_nothing_else(tmp_path: Path) -> None:
    without, with_revision = FakeClock(), FakeClock()
    api_without, api_with = FakeApi(without), FakeApi(with_revision)

    assert run(tmp_path / "a", without, api_without, *ONE_DATASET) == 0
    assert run(tmp_path / "b", with_revision, api_with, *ONE_DATASET, "--revision", "fb1ed45") == 0

    plain, tagged = load(tmp_path / "a"), load(tmp_path / "b")
    assert tagged["revision"] == "fb1ed45"
    assert {**tagged, "revision": None} == plain
    assert [query_text(r) for r in api_with.requests] == [
        query_text(r) for r in api_without.requests
    ]


def test_samples_keep_order_values_and_meta(tmp_path: Path) -> None:
    lagging = {
        **SODA_HEADERS,
        "X-SODA2-Secondary": "pg.pg14-c-fedramp-prod",
        "X-SODA2-Data-Out-Of-Date": '["erm2-nwe9"]',
        "X-SODA2-Cached": "true",
    }
    scripted = {
        "count": {
            1: rows_reply(lambda a: [{a[0]: "92449"}]),
            2: rows_reply(lambda a: [{a[0]: "0"}], lagging),
            3: rows_reply(lambda a: [{a[0]: "92449"}]),
        }
    }
    clock = FakeClock()

    api = FakeApi(clock, scripted)
    assert run(tmp_path, clock, api, *ONE_DATASET, "--count-samples", "3") == 0

    record = load(tmp_path)
    counts = record["count"]["samples"]
    assert [s["value"] for s in counts[:3]] == [92449, 0, 92449]
    assert [s["meta"]["x-soda2-secondary"] for s in counts[:3]] == [
        "pg.pg13-a-fedramp-prod",
        "pg.pg14-c-fedramp-prod",
        "pg.pg13-a-fedramp-prod",
    ]
    # Out of date and cached are observations, not errors.
    assert counts[1]["meta"]["x-soda2-data-out-of-date"] == '["erm2-nwe9"]'
    assert counts[1]["meta"]["x-soda2-cached"] == "true"
    assert not any("error" in s for section in SECTIONS for s in record[section]["samples"])

    first = record["freshness"]["samples"][0]
    assert list(first) == ["sample", "started_at", "elapsed_ms", "query", "meta", "value", "empty"]
    assert first["sample"] == 1
    assert first["started_at"] == "2026-12-02T18:17:00.123Z"
    assert first["elapsed_ms"] == 500
    assert first["meta"] == EXPECTED_META
    assert first["value"] == FRESHNESS  # stored as returned
    assert first["empty"] is False
    assert record["freshness"]["samples"][1]["started_at"] == "2026-12-02T18:17:00.623Z"
    assert record["batches"]["samples"][0]["batches"] == [
        {"updated_at": BATCH_TIME, "rows": 531552}
    ]


def test_queries_use_unique_aliases_and_the_verified_batch_form(tmp_path: Path) -> None:
    clock = FakeClock()
    api = FakeApi(clock)

    assert run(tmp_path / "a", clock, api, *ONE_DATASET) == 0

    record = load(tmp_path / "a")
    assert record["freshness"]["samples"][0]["query"] == f"SELECT max(:updated_at) AS m_{TAG}_1"
    assert record["count"]["samples"][1]["query"] == f"SELECT count(*) AS c_{TAG}_2"
    assert record["batches"]["samples"][2]["query"] == (
        f"SELECT :updated_at AS t_{TAG}_3, count(*) AS n_{TAG}_3 "
        f"WHERE :updated_at > '{LOOKBACK_SINCE}' GROUP BY :updated_at ORDER BY :updated_at"
    )
    sent = [query_text(request) for request in api.requests]
    stored = [s["query"] for section in SECTIONS for s in record[section]["samples"]]
    assert sent == stored
    first_run_aliases = [alias for query in sent for alias in aliases(query)]
    assert len(first_run_aliases) == len(set(first_run_aliases))

    later = FakeClock(RUN_START + timedelta(hours=3))
    later_api = FakeApi(later)
    assert run(tmp_path / "b", later, later_api, *ONE_DATASET) == 0
    later_aliases = {alias for r in later_api.requests for alias in aliases(query_text(r))}
    assert later_aliases.isdisjoint(first_run_aliases)


def test_query_error_is_recorded_and_the_run_continues(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    clock = FakeClock()
    api = FakeApi(clock, {"count": {2: error_reply(400, "boom")}})

    assert run(tmp_path, clock, api, *ONE_DATASET, "--count-samples", "4") == 0

    counts = load(tmp_path)["count"]["samples"]
    assert counts[1]["error"] == f"HTTPStatusError: HTTP 400 from dataset {DATASET}: boom"
    assert counts[1]["meta"] == EXPECTED_META
    assert "value" not in counts[1]
    assert [s["value"] for s in counts[2:]] == [23345678, 23345678]
    assert f"{DATASET} count sample 2: HTTPStatusError" in caplog.text


def test_unexpected_answers_are_recorded_with_meta(tmp_path: Path) -> None:
    def not_a_list(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"rows": []}, headers=SODA_HEADERS)

    scripted = {
        "count": {1: rows_reply(lambda a: [{a[0]: "abc"}]), 2: not_a_list},
        "batches": {1: rows_reply(lambda a: [{a[1]: "5"}])},
    }
    clock = FakeClock()

    # A third count sample answers normally, so the count section still has an answer.
    api = FakeApi(clock, scripted)
    assert run(tmp_path, clock, api, *ONE_DATASET, "--count-samples", "3") == 0

    record = load(tmp_path)
    counts = record["count"]["samples"]
    assert counts[0]["error"] == (
        f"UnexpectedResponseError: c_{TAG}_1 is not a non-negative integer: 'abc'"
    )
    assert counts[1]["error"].startswith("UnexpectedResponseError: Expected a JSON list")
    assert counts[0]["meta"] == counts[1]["meta"] == EXPECTED_META
    assert record["batches"]["samples"][0]["error"] == (
        f"UnexpectedResponseError: Batch row 1 has no t_{TAG}_1"
    )


def test_network_error_is_recorded_with_empty_meta(tmp_path: Path) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    # The client tries five times before the sample counts as failed.
    clock = FakeClock()
    api = FakeApi(clock, {"freshness": dict.fromkeys(range(1, 6), refuse)})

    assert run(tmp_path, clock, api, *ONE_DATASET) == 0

    freshness = load(tmp_path)["freshness"]["samples"]
    assert freshness[0]["error"] == "ConnectError: connection refused"
    assert freshness[0]["meta"] == {}
    assert freshness[0]["elapsed_ms"] == 2500  # retries included
    assert freshness[1]["value"] == FRESHNESS


def test_empty_answers_are_valid_answers(tmp_path: Path) -> None:
    scripted = {
        "freshness": {1: rows_reply(lambda a: [])},
        "batches": {1: rows_reply(lambda a: [])},
    }
    clock = FakeClock()

    assert run(tmp_path, clock, FakeApi(clock, scripted), *ONE_DATASET) == 0

    record = load(tmp_path)
    empty_freshness = record["freshness"]["samples"][0]
    assert (empty_freshness["value"], empty_freshness["empty"]) == (None, True)
    assert "error" not in empty_freshness
    empty_batches = record["batches"]["samples"][0]
    assert (empty_batches["batches"], empty_batches["truncated"]) == ([], False)
    assert "error" not in empty_batches


def test_section_without_answers_exits_1_and_still_writes_the_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    clock = FakeClock()
    api = FakeApi(clock, {"count": dict.fromkeys(range(1, 4), error_reply(400, "boom"))})

    assert run(tmp_path, clock, api, *ONE_DATASET, "--count-samples", "3") == 1

    counts = load(tmp_path)["count"]["samples"]
    assert len(counts) == 3
    assert all("error" in s for s in counts)
    assert f"{DATASET}: no answer at all in count" in caplog.text


def test_full_batch_page_is_flagged_truncated() -> None:
    two_rows = rows_reply(lambda a: [{a[0]: BATCH_TIME, a[1]: "3"}, {a[0]: FRESHNESS, a[1]: "4"}])
    clock = FakeClock()
    api = FakeApi(clock, {"batches": {1: two_rows}})
    settings = Settings(freshness_samples=1, count_samples=1, batch_samples=2, batch_page_size=2)

    with make_client(api) as client:
        record = measure_dataset(
            client, DATASET, RUN_START, settings, clock.wall, clock.monotonic, deadline=1e9
        )

    full, short = record["batches"]["samples"]
    assert full["truncated"] is True
    assert len(full["batches"]) == 2
    assert short["truncated"] is False


def test_time_budget_skips_remaining_samples(tmp_path: Path) -> None:
    # Budget 60 s, each request 25 s: samples start at 0, 25 and 50 s; the rest is skipped.
    clock = FakeClock()
    api = FakeApi(clock, seconds_per_request=25)
    args = ("--max-minutes", "1", "--freshness-samples", "4", "--count-samples", "1")

    assert run(tmp_path, clock, api, *ONE_DATASET, *args, "--batch-samples", "1") == 1

    record = load(tmp_path)
    freshness = record["freshness"]["samples"]
    assert [s["elapsed_ms"] for s in freshness] == [25000, 25000, 25000, None]
    skipped = [freshness[3], *record["count"]["samples"], *record["batches"]["samples"]]
    for sample in skipped:
        assert sample["elapsed_ms"] is None
        assert sample["meta"] == {}
        assert sample["error"] == "skipped: run time budget of 1 min exhausted"
        assert sample["query"]
    assert len(api.requests) == 3


@pytest.mark.parametrize("failing", ["dump", "replace"])
def test_failed_write_leaves_no_partial_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failing: str,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    target = measure_source.json if failing == "dump" else measure_source.os
    monkeypatch.setattr(target, failing, fail)
    clock = FakeClock()

    assert run(tmp_path, clock, FakeApi(clock), *ONE_DATASET) == 1

    assert files_under(tmp_path) == []  # neither the final file nor a temporary file
    assert "Could not write" in caplog.text
    assert "OSError: disk full" in caplog.text


def test_token_never_appears_in_files_or_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    def echo_token(reply: Reply) -> Reply:
        # A server echoing the request header back must not get it into files or logs.
        def wrapped(request: httpx.Request) -> httpx.Response:
            response = reply(request)
            response.headers["X-App-Token"] = request.headers["X-App-Token"]
            return response

        return wrapped

    scripted = {
        "freshness": {n: echo_token(default_reply) for n in range(1, 11)},
        "count": {1: echo_token(error_reply(400, "bad query"))},
    }
    clock = FakeClock()

    assert run(tmp_path, clock, FakeApi(clock, scripted), *ONE_DATASET) == 0

    assert DUMMY_APP_KEY not in (tmp_path / DATASET / "2026" / "12" / FILE_NAME).read_text()
    assert DUMMY_APP_KEY not in caplog.text


def test_missing_token_exits_2_without_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(APP_TOKEN_ENV, raising=False)

    assert main(["--out-dir", str(tmp_path)]) == 2

    assert files_under(tmp_path) == []
    assert APP_TOKEN_ENV in caplog.text


@pytest.mark.parametrize(
    "args",
    [
        ["--dataset", "../etc"],
        ["--dataset", "erm2-nwe9", "--dataset", "erm2-nwe9"],
        ["--count-samples", "0"],
        ["--max-minutes", "ten"],
    ],
)
def test_invalid_arguments_exit_2(tmp_path: Path, args: list[str]) -> None:
    def no_client() -> SodaClient:
        raise AssertionError("no client expected")

    with pytest.raises(SystemExit) as excinfo:
        main(["--out-dir", str(tmp_path), *args], client_factory=no_client)

    assert excinfo.value.code == 2
