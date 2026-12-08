"""Tests for the SODA3 client. All HTTP traffic goes through httpx.MockTransport."""

import json
from collections.abc import Callable

import httpx
import pytest

from ingestion.soda import (
    APP_TOKEN_ENV,
    MAX_ERROR_MESSAGE_CHARS,
    MissingAppTokenError,
    RetryAfterTooLongError,
    SodaClient,
    UnexpectedResponseError,
    api_error_code,
    is_no_secondary_error,
    out_of_date_state,
    response_metadata,
    validate_dataset_id,
)

DUMMY_APP_KEY = "dummy-value-for-tests"
DATASET = "abcd-1234"
TYPE_MISMATCH = "Type mismatch: expected floating_timestamp, but found fixed_timestamp"
TYPE_MISMATCH_CODE = "soql.analyzer.typechecker.type-mismatch"
NO_SECONDARIES_FOR_ALL = "soql.query-coordinator.no-secondaries-for-all-datasets"
NO_SECONDARIES_FOR_ONE = "soql.query-coordinator.no-secondaries-for-dataset"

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


def test_whitespace_only_token_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(APP_TOKEN_ENV, " \t\n ")

    with pytest.raises(MissingAppTokenError, match=APP_TOKEN_ENV):
        SodaClient()
    with pytest.raises(MissingAppTokenError):
        SodaClient("   ")


def test_token_is_sent_stripped() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[])

    with SodaClient(f"  {DUMMY_APP_KEY}\n", transport=httpx.MockTransport(handler)) as client:
        client.query(DATASET, "SELECT *", 1, 10)

    assert seen[0].headers["X-App-Token"] == DUMMY_APP_KEY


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


@pytest.mark.parametrize(("header", "expected_sleep"), [("120", 120.0), ("300", 300.0)])
def test_retry_after_is_honoured_up_to_the_limit(header: str, expected_sleep: float) -> None:
    responses = iter(
        [httpx.Response(429, headers={"Retry-After": header}), httpx.Response(200, json=[])]
    )
    sleeps: list[float] = []

    with make_client(lambda request: next(responses), sleeps) as client:
        client.query(DATASET, "SELECT *", 1, 10)

    assert sleeps == [expected_sleep]


def test_retry_after_above_limit_raises_without_waiting() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "600"})

    sleeps: list[float] = []
    with (
        make_client(handler, sleeps) as client,
        pytest.raises(RetryAfterTooLongError) as excinfo,
    ):
        client.query(DATASET, "SELECT *", 1, 10)

    assert isinstance(excinfo.value, httpx.HTTPStatusError)
    assert str(excinfo.value) == (
        f"HTTP 429 from dataset {DATASET}: Retry-After of 600 s exceeds the 300 s limit; "
        "not retrying"
    )
    assert calls == 1
    assert sleeps == []


@pytest.mark.parametrize("header", ["soon", "-5", "inf", "nan", "Wed, 21 Oct 2026 07:28:00 GMT"])
def test_invalid_retry_after_falls_back_to_backoff(header: str) -> None:
    responses = iter(
        [httpx.Response(503, headers={"Retry-After": header}), httpx.Response(200, json=[])]
    )
    sleeps: list[float] = []

    with make_client(lambda request: next(responses), sleeps) as client:
        client.query(DATASET, "SELECT *", 1, 10)

    assert sleeps == [1.0]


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


def test_client_error_includes_api_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": TYPE_MISMATCH})

    with make_client(handler, []) as client, pytest.raises(httpx.HTTPStatusError) as excinfo:
        client.query(DATASET, "SELECT date_trunc_ymd(:created_at)", 1, 10)

    message = str(excinfo.value)
    assert message.splitlines()[0] == f"HTTP 400 from dataset {DATASET}: {TYPE_MISMATCH}"
    assert excinfo.value.response.status_code == 400
    assert DUMMY_APP_KEY not in message


def test_client_error_appends_api_code() -> None:
    body = {"code": TYPE_MISMATCH_CODE, "error": True, "message": TYPE_MISMATCH}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json=body)

    with make_client(handler, []) as client, pytest.raises(httpx.HTTPStatusError) as excinfo:
        client.query(DATASET, "SELECT date_trunc_ymd(:created_at)", 1, 10)

    assert str(excinfo.value) == (
        f"HTTP 400 from dataset {DATASET}: {TYPE_MISMATCH} ({TYPE_MISMATCH_CODE})"
    )


def test_client_error_with_non_json_body_is_one_truncated_line() -> None:
    body = "<html>\n<body>" + "x" * 1000 + "</body>\n</html>"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text=body)

    with make_client(handler, []) as client, pytest.raises(httpx.HTTPStatusError) as excinfo:
        client.query(DATASET, "SELECT *", 1, 10)

    message = str(excinfo.value)
    prefix = f"HTTP 400 from dataset {DATASET}: "
    detail = message.removeprefix(prefix)
    assert message.startswith(prefix)
    assert "\n" not in message
    assert detail.startswith("<html> <body>xxx")
    assert detail.endswith("…")
    assert len(detail) == MAX_ERROR_MESSAGE_CHARS


def test_error_after_last_attempt_includes_last_api_message() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, json={"message": f"attempt {calls}"})

    with make_client(handler, []) as client, pytest.raises(httpx.HTTPStatusError) as excinfo:
        client.query(DATASET, "SELECT *", 1, 10)

    assert str(excinfo.value) == f"HTTP 500 from dataset {DATASET}: attempt 5"
    assert calls == 5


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


def test_pagination_ends_on_empty_page_when_rows_fill_pages_exactly() -> None:
    rows_per_page = {1: 2, 2: 2, 3: 0}
    requested_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page_number = json.loads(request.content)["page"]["pageNumber"]
        requested_pages.append(page_number)
        rows = [{"unique_key": f"{page_number}-{i}"} for i in range(rows_per_page[page_number])]
        return httpx.Response(200, json=rows)

    with make_client(handler, []) as client:
        pages = list(client.iter_pages(DATASET, "SELECT * ORDER BY unique_key", page_size=2))

    assert [len(page) for page in pages] == [2, 2]
    assert requested_pages == [1, 2, 3]


# Header names as a server might send them (mixed case), with values observed on 2026-12-02.
SODA_HEADERS = {
    "X-SODA2-Secondary": "pg.pg14-c-fedramp-prod",
    "X-SODA2-Cached": "false",
    "X-SODA2-Data-Out-Of-Date": '["erm2-nwe9"]',
    "X-Socrata-RequestId": "abc123",
    "X-Socrata-Region": "aws-us-east-1-fedramp-prod",
    "Last-Modified": "Wed, 02 Dec 2026 18:17:01 GMT",
    "Date": "Wed, 02 Dec 2026 18:17:01 GMT",
}
EXPECTED_METADATA = {name.lower(): value for name, value in SODA_HEADERS.items()}


def test_query_with_metadata_keeps_only_allowlisted_headers() -> None:
    extra = {"Set-Cookie": "session=secret", "Server": "nginx", "X-Other": "1"}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"m": "x"}], headers={**SODA_HEADERS, **extra})

    with make_client(handler, []) as client:
        result = client.query_with_metadata(DATASET, "SELECT max(:updated_at) AS m", 1, 1)

    assert result.rows == [{"m": "x"}]
    assert result.metadata == EXPECTED_METADATA


def test_query_with_metadata_leaves_out_absent_headers() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[], headers={"X-SODA2-Secondary": "pg.pg13-a-fedramp-prod"})

    with make_client(handler, []) as client:
        result = client.query_with_metadata(DATASET, "SELECT *", 1, 10)

    assert result.metadata == {"x-soda2-secondary": "pg.pg13-a-fedramp-prod"}


def test_metadata_comes_from_final_attempt() -> None:
    responses = iter(
        [
            httpx.Response(503, headers={"X-SODA2-Secondary": "copy-a"}),
            httpx.Response(200, json=[], headers={"X-SODA2-Secondary": "copy-b"}),
        ]
    )

    with make_client(lambda request: next(responses), []) as client:
        result = client.query_with_metadata(DATASET, "SELECT *", 1, 10)

    assert result.metadata == {"x-soda2-secondary": "copy-b"}


def test_metadata_never_contains_the_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # A server echoing the request header back must not get it into the metadata.
        echoed = {"X-App-Token": request.headers["X-App-Token"]}
        return httpx.Response(200, json=[], headers={**SODA_HEADERS, **echoed})

    with make_client(handler, []) as client:
        result = client.query_with_metadata(DATASET, "SELECT *", 1, 10)

    assert DUMMY_APP_KEY not in json.dumps(result.metadata)
    assert result.metadata == EXPECTED_METADATA


def test_metadata_of_failed_response_via_status_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": TYPE_MISMATCH}, headers=SODA_HEADERS)

    with make_client(handler, []) as client, pytest.raises(httpx.HTTPStatusError) as excinfo:
        client.query_with_metadata(DATASET, "SELECT *", 1, 10)

    assert response_metadata(excinfo.value.response) == EXPECTED_METADATA


def test_query_returns_the_same_rows_as_query_with_metadata() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"unique_key": "1"}], headers=SODA_HEADERS)

    with make_client(handler, []) as client:
        rows = client.query(DATASET, "SELECT *", 1, 10)
        result = client.query_with_metadata(DATASET, "SELECT *", 1, 10)

    assert rows == result.rows == [{"unique_key": "1"}]


@pytest.mark.parametrize(
    "body",
    [b'{"message": "not a list"}', b"<html>maintenance</html>"],
    ids=["non-list JSON", "invalid JSON"],
)
def test_unexpected_response_error_carries_metadata(body: bytes) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=SODA_HEADERS, content=body)

    with make_client(handler, []) as client, pytest.raises(UnexpectedResponseError) as excinfo:
        client.query_with_metadata(DATASET, "SELECT *", 1, 10)

    assert excinfo.value.metadata == EXPECTED_METADATA


def test_unexpected_response_error_metadata_defaults_to_empty() -> None:
    assert UnexpectedResponseError("Unexpected count(*) response: []").metadata == {}


INVALID_DATASET_IDS = ["../x", "abcd1234", "ABCD-1234", "abcd-1234/../x", "abcd-12345", ""]


@pytest.mark.parametrize("dataset_id", INVALID_DATASET_IDS)
def test_invalid_dataset_id_is_rejected_before_any_request(dataset_id: str) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=[])

    with make_client(handler, []) as client:
        with pytest.raises(ValueError, match="Invalid dataset ID"):
            client.query(dataset_id, "SELECT *", 1, 10)
        with pytest.raises(ValueError, match="Invalid dataset ID"):
            client.query_with_metadata(dataset_id, "SELECT *", 1, 10)
        with pytest.raises(ValueError, match="Invalid dataset ID"):
            list(client.iter_pages(dataset_id, "SELECT * ORDER BY unique_key", page_size=2))

    assert requests == []


def test_valid_dataset_ids_pass_validation() -> None:
    assert validate_dataset_id("erm2-nwe9") == "erm2-nwe9"
    assert validate_dataset_id("76ig-c548") == "76ig-c548"


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("[]", "current"),
        ('["76ig-c548"]', "current"),
        ('["erm2-nwe9"]', "stale"),
        ('["76ig-c548", "erm2-nwe9"]', "stale"),
        (None, "unknown"),
        ("", "unknown"),
        ("not json", "unknown"),
        ('{"erm2-nwe9": true}', "unknown"),
        ('"erm2-nwe9"', "unknown"),
        ("[1]", "unknown"),
    ],
)
def test_out_of_date_state(header: str | None, expected: str) -> None:
    metadata = {} if header is None else {"x-soda2-data-out-of-date": header}

    assert out_of_date_state(metadata, "erm2-nwe9") == expected


def test_out_of_date_state_reads_metadata_from_a_response() -> None:
    # The header arrives in mixed case; response_metadata lowercases the allowlisted names.
    lagging = {**SODA_HEADERS, "X-SODA2-Data-Out-Of-Date": '["erm2-nwe9"]'}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[], headers=lagging)

    with make_client(handler, []) as client:
        result = client.query_with_metadata("erm2-nwe9", "SELECT *", 1, 10)

    assert out_of_date_state(result.metadata, "erm2-nwe9") == "stale"
    assert out_of_date_state(result.metadata, "76ig-c548") == "current"


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (
            httpx.Response(400, json={"code": TYPE_MISMATCH_CODE, "message": "x"}),
            TYPE_MISMATCH_CODE,
        ),
        (httpx.Response(400, json={"message": TYPE_MISMATCH}), None),
        (httpx.Response(400, json={"code": 42}), None),
        (httpx.Response(400, json=[{"code": TYPE_MISMATCH_CODE}]), None),
        (httpx.Response(400, content=b"{not json"), None),
        (httpx.Response(400, content=b""), None),
    ],
    ids=["code", "no code", "non-string code", "JSON list", "invalid JSON", "empty body"],
)
def test_api_error_code(response: httpx.Response, expected: str | None) -> None:
    assert api_error_code(response) == expected


@pytest.mark.parametrize("code", [NO_SECONDARIES_FOR_ALL, NO_SECONDARIES_FOR_ONE])
def test_no_secondary_codes_are_recognised(code: str) -> None:
    assert is_no_secondary_error(httpx.Response(400, json={"code": code, "message": "x"}))


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"code": TYPE_MISMATCH_CODE}),
        httpx.Response(500, json={"code": NO_SECONDARIES_FOR_ALL}),
        httpx.Response(400, json={"code": NO_SECONDARIES_FOR_ALL.upper()}),
        httpx.Response(400, json={"code": f" {NO_SECONDARIES_FOR_ALL} "}),
        httpx.Response(400, content=b"No secondaries available"),
    ],
    ids=["other 400 code", "status 500", "other case", "surrounding spaces", "non-JSON body"],
)
def test_other_errors_are_not_no_secondary(response: httpx.Response) -> None:
    assert not is_no_secondary_error(response)
