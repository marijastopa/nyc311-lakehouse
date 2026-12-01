"""Tests for the SODA3 client. All HTTP traffic goes through httpx.MockTransport."""

import json
from collections.abc import Callable

import httpx
import pytest

from ingestion.soda import (
    APP_TOKEN_ENV,
    MissingAppTokenError,
    SodaClient,
    UnexpectedResponseError,
)

DUMMY_APP_KEY = "dummy-value-for-tests"
DATASET = "abcd-1234"

Handler = Callable[[httpx.Request], httpx.Response]


def make_client(handler: Handler, sleeps: list[float]) -> SodaClient:
    return SodaClient(DUMMY_APP_KEY, transport=httpx.MockTransport(handler), sleep=sleeps.append)


def test_sends_app_token_header_and_query_body() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[{"unique_key": "1"}])

    with make_client(handler, []) as client:
        rows = client.query(DATASET, "SELECT *", page_number=3, page_size=50)

    assert rows == [{"unique_key": "1"}]
    request = seen[0]
    assert request.headers["X-App-Token"] == DUMMY_APP_KEY
    assert request.method == "POST"
    assert request.url.path == f"/api/v3/views/{DATASET}/query.json"
    assert json.loads(request.content) == {
        "query": "SELECT *",
        "page": {"pageNumber": 3, "pageSize": 50},
    }


def test_missing_token_raises_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(APP_TOKEN_ENV, raising=False)

    with pytest.raises(MissingAppTokenError, match=APP_TOKEN_ENV):
        SodaClient()


def test_retries_once_after_429() -> None:
    responses = iter([httpx.Response(429), httpx.Response(200, json=[])])
    sleeps: list[float] = []

    with make_client(lambda request: next(responses), sleeps) as client:
        assert client.query(DATASET, "SELECT *", 1, 10) == []

    assert sleeps == [1.0]


def test_numeric_retry_after_overrides_backoff() -> None:
    responses = iter(
        [httpx.Response(503, headers={"Retry-After": "7"}), httpx.Response(200, json=[])]
    )
    sleeps: list[float] = []

    with make_client(lambda request: next(responses), sleeps) as client:
        client.query(DATASET, "SELECT *", 1, 10)

    assert sleeps == [7.0]


def test_retries_transport_errors() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, json=[])

    sleeps: list[float] = []
    with make_client(handler, sleeps) as client:
        client.query(DATASET, "SELECT *", 1, 10)

    assert calls == 2
    assert sleeps == [1.0]


def test_client_error_raises_without_retry() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"message": "bad query"})

    sleeps: list[float] = []
    with make_client(handler, sleeps) as client, pytest.raises(httpx.HTTPStatusError):
        client.query(DATASET, "SELECT nonsense", 1, 10)

    assert calls == 1
    assert sleeps == []


def test_gives_up_after_max_attempts() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500)

    sleeps: list[float] = []
    with make_client(handler, sleeps) as client, pytest.raises(httpx.HTTPStatusError):
        client.query(DATASET, "SELECT *", 1, 10)

    assert calls == 5
    assert sleeps == [1.0, 2.0, 4.0, 8.0]


def test_non_json_body_raises_unexpected_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>maintenance</html>")

    with (
        make_client(handler, []) as client,
        pytest.raises(UnexpectedResponseError, match=rf"{DATASET}.*HTTP 200") as excinfo,
    ):
        client.query(DATASET, "SELECT *", 1, 10)

    assert isinstance(excinfo.value.__cause__, ValueError)


def test_pagination_stops_on_short_page() -> None:
    rows_per_page = {1: 2, 2: 2, 3: 1}
    requested_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page_number = json.loads(request.content)["page"]["pageNumber"]
        requested_pages.append(page_number)
        rows = [{"unique_key": f"{page_number}-{i}"} for i in range(rows_per_page[page_number])]
        return httpx.Response(200, json=rows)

    with make_client(handler, []) as client:
        pages = list(client.iter_pages(DATASET, "SELECT * ORDER BY unique_key", page_size=2))

    assert [len(page) for page in pages] == [2, 2, 1]
    assert requested_pages == [1, 2, 3]
