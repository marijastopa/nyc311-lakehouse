"""Minimal client for the SODA3 query API of NYC Open Data (Socrata).

Transient failures (HTTP 429, 500, 502, 503 and 504, and network errors) are retried with
exponential backoff.
A numeric Retry-After header is honoured up to MAX_RETRY_AFTER_SECONDS (300 s); a longer
requested delay fails immediately with RetryAfterTooLongError instead of waiting.

query_with_metadata() also returns an allowlist of response headers (RESPONSE_METADATA_HEADERS),
for example which backend copy answered. Request headers are never read.
"""

import json
import logging
import math
import os
import re
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Literal, Self

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://data.cityofnewyork.us"
APP_TOKEN_ENV = "NYC_OPEN_DATA_APP_TOKEN"  # noqa: S105 - variable name, not a secret

# Socrata dataset IDs ("four-four"), for example erm2-nwe9.
DATASET_ID_PATTERN = re.compile(r"[a-z0-9]{4}-[a-z0-9]{4}")
NON_NEGATIVE_INTEGER = re.compile(r"[0-9]+")

# Large pages are slow: in the first real download the first 10,000-row page took about 40 s
# and one request exceeded 60 s, so reads get far more time than connects.
DEFAULT_TIMEOUT = httpx.Timeout(120.0, connect=10.0)

RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 5
INITIAL_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 30.0
MAX_RETRY_AFTER_SECONDS = 300.0
MAX_ERROR_MESSAGE_CHARS = 300

# HTTP 400 codes for a valid query that no backend copy can serve at the moment; the caller
# treats them like a stale answer (ADR 0012, decision b).
NO_SECONDARY_ERROR_CODES = frozenset(
    {
        "soql.query-coordinator.no-secondaries-for-all-datasets",
        "soql.query-coordinator.no-secondaries-for-dataset",
    }
)

# Response headers kept as query metadata, by lowercase name. An allowlist, so cookies and any
# other unexpected header are never stored. The x-soda2-* headers are undocumented: they were
# present on every SODA3 response on 2026-12-02. The meanings below are observations from
# small probes that day (3 and 20 requests), not documentation; the values are recorded as
# data and not relied on by this client.
RESPONSE_METADATA_HEADERS = frozenset(
    {
        "x-soda2-secondary",  # observed: names the backend copy that answered
        "x-soda2-cached",  # observed: "true" when the same query text was answered before
        "x-soda2-data-out-of-date",  # observed: lists the dataset when the copy is stale
        "x-socrata-requestid",
        "x-socrata-region",
        "last-modified",  # observed: appears to be the creation time of the cache entry
        "date",
    }
)

Row = dict[str, Any]


@dataclass(frozen=True)
class QueryResult:
    """One page of rows plus allowlisted metadata of the response that delivered it."""

    rows: list[Row]
    metadata: dict[str, str]


class MissingAppTokenError(RuntimeError):
    """No NYC Open Data app token is configured."""


class UnexpectedResponseError(RuntimeError):
    """The API returned a body that does not have the expected shape.

    metadata holds the allowlisted headers of that response (see response_metadata) when the
    response is known, and is empty otherwise.
    """

    def __init__(self, message: str, *, metadata: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.metadata: dict[str, str] = dict(metadata) if metadata else {}


class RetryAfterTooLongError(httpx.HTTPStatusError):
    """The server asked to wait longer than MAX_RETRY_AFTER_SECONDS before retrying."""


def validate_dataset_id(dataset_id: str) -> str:
    """Return dataset_id if it has the Socrata four-four form (abcd-1234); else ValueError.

    The ID becomes part of the request path (and of output file paths in the command-line
    tools), so anything else, such as "../x", is rejected before a request is sent.
    """
    if not DATASET_ID_PATTERN.fullmatch(dataset_id):
        raise ValueError(f"Invalid dataset ID {dataset_id!r}: expected the form abcd-1234")
    return dataset_id


def backoff_delay(attempt: int) -> float:
    """Delay before retrying after the given failed attempt (1-based): 1 s, 2 s, 4 s, ..."""
    return min(INITIAL_BACKOFF_SECONDS * 2 ** (attempt - 1), MAX_BACKOFF_SECONDS)


def retry_after_seconds(response: httpx.Response) -> float | None:
    """Numeric Retry-After header value in seconds, or None if it is missing or invalid.

    HTTP dates are not parsed and count as invalid, as do negative and non-finite values.
    The caller compares the value with MAX_RETRY_AFTER_SECONDS.
    """
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def error_body(response: httpx.Response) -> dict[str, Any]:
    """The JSON object of an error response, or an empty dict for any other body."""
    try:
        data = response.json()
    except ValueError:  # not JSON, including an empty body
        return {}
    return data if isinstance(data, dict) else {}


def api_error_message(response: httpx.Response) -> str:
    """One-line, truncated description of an error response, taken from its body.

    SODA3 error bodies are JSON objects with code, error, message, status, data and source:
    the message is used, followed by the code in parentheses. Any other body is used as text.
    Only the response body is read, so request headers (and the app token) never appear.
    """
    text = ""
    data = error_body(response)
    if isinstance(data.get("message"), str):
        text = data["message"]
        code = data.get("code")
        if text.strip() and isinstance(code, str) and code.strip():
            text = f"{text} ({code})"
    if not text.strip():
        text = response.text
    text = " ".join(text.split()) or response.reason_phrase or "no response body"
    if len(text) > MAX_ERROR_MESSAGE_CHARS:
        text = text[: MAX_ERROR_MESSAGE_CHARS - 1] + "…"
    return text


def api_error_code(response: httpx.Response) -> str | None:
    """The code of a SODA3 error body, or None if the body has no string code."""
    code = error_body(response).get("code")
    return code if isinstance(code, str) else None


def is_no_secondary_error(response: httpx.Response) -> bool:
    """Whether the response is an HTTP 400 with one of NO_SECONDARY_ERROR_CODES, matched exactly."""
    return response.status_code == 400 and api_error_code(response) in NO_SECONDARY_ERROR_CODES


def response_metadata(response: httpx.Response) -> dict[str, str]:
    """Allowlisted response headers by lowercase name, with values exactly as received.

    Headers that are absent are left out. A header sent more than once is joined with ", "
    (httpx behaviour). Only response headers are read, so the app token cannot appear here.
    """
    return {
        name: value
        for name in sorted(RESPONSE_METADATA_HEADERS)
        if (value := response.headers.get(name)) is not None
    }


OutOfDateState = Literal["current", "stale", "unknown"]


def out_of_date_state(metadata: Mapping[str, str], dataset_id: str) -> OutOfDateState:
    """How the answering backend copy rates its data for dataset_id (x-soda2-data-out-of-date).

    The header is undocumented; observed on 2026-12-02, it is a JSON list that names the
    dataset when the copy is stale and is [] otherwise.
      current  the header is a JSON list of strings that does not contain dataset_id
      stale    the list contains dataset_id
      unknown  the header is missing, is not valid JSON, or is not a list of strings
    This function only interprets the header; the caller decides what to do with an answer.
    """
    value = metadata.get("x-soda2-data-out-of-date")
    if value is None:
        return "unknown"
    try:
        parsed = json.loads(value)
    except ValueError:
        return "unknown"
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        return "unknown"
    return "stale" if dataset_id in parsed else "current"


def format_timestamp(moment: datetime) -> str:
    """ISO 8601 in UTC with milliseconds and a Z suffix, for example 2026-12-02T18:17:00.123Z."""
    if moment.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    utc = moment.astimezone(UTC)
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def run_tag(run_start: datetime) -> str:
    """Run identifier for column aliases (a valid SoQL identifier part): 20261202t181700z."""
    return f"{run_start.astimezone(UTC):%Y%m%dt%H%M%Sz}"


def parse_count(value: Any, what: str) -> int:
    """A count as returned by the API (a string of digits) parsed to int."""
    if isinstance(value, str) and NON_NEGATIVE_INTEGER.fullmatch(value):
        return int(value)
    raise UnexpectedResponseError(f"{what} is not a non-negative integer: {value!r}")


def status_error(response: httpx.Response, dataset_id: str) -> httpx.HTTPStatusError:
    """HTTPStatusError whose first line names the status, the dataset and the API's message."""
    # The error keeps a reference to the request, whose headers contain the app token:
    # never log exc.request or its headers. The message itself contains no headers.
    return httpx.HTTPStatusError(
        f"HTTP {response.status_code} from dataset {dataset_id}: {api_error_message(response)}",
        request=response.request,
        response=response,
    )


class SodaClient:
    """Posts SoQL queries to the SODA3 query endpoint, with retries on transient errors.

    Every request is a POST, but SoQL queries only read data, so repeating a request cannot
    change anything on the server and retrying it is safe.

    Worst case for one request, from the constants above: DEFAULT_MAX_ATTEMPTS (5) attempts
    of up to 10 s connect + 120 s read each (DEFAULT_TIMEOUT), 650 s, plus four waits of up to
    MAX_RETRY_AFTER_SECONDS, 1,200 s: about 1,850 s, or 31 minutes, before it fails. httpx
    applies the read timeout to each read, not to the whole response, so a response that keeps
    trickling in can take longer. Task timeouts (Airflow in Phase 3, the measurement workflow)
    must allow for this.

    The app token is sent only in the X-App-Token header and is never logged.
    """

    def __init__(
        self,
        app_token: str | None = None,
        *,
        base_url: str = BASE_URL,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> None:
        raw_token = app_token if app_token is not None else os.environ.get(APP_TOKEN_ENV, "")
        token = raw_token.strip()
        if not token:
            raise MissingAppTokenError(
                f"{APP_TOKEN_ENV} is not set or is empty. "
                "Add it to .envrc.local and run `direnv allow`."
            )
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._sleep = sleep
        self._max_attempts = max_attempts
        self._client = httpx.Client(
            base_url=base_url,
            headers={"X-App-Token": token, "Accept": "application/json"},
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def query(self, dataset_id: str, soql: str, page_number: int, page_size: int) -> list[Row]:
        """Run one SoQL query and return one page of rows (page numbers start at 1)."""
        return self.query_with_metadata(dataset_id, soql, page_number, page_size).rows

    def query_with_metadata(
        self, dataset_id: str, soql: str, page_number: int, page_size: int
    ) -> QueryResult:
        """Like query(), plus the allowlisted headers of the response (see response_metadata).

        The metadata comes from the final attempt, after any retries. If the query fails with
        HTTPStatusError, response_metadata(exc.response) gives the same for that final, failed
        response. If the body is not a JSON list of objects (including invalid JSON),
        UnexpectedResponseError is raised and carries the same metadata in its metadata
        attribute.
        """
        validate_dataset_id(dataset_id)
        body = {"query": soql, "page": {"pageNumber": page_number, "pageSize": page_size}}
        response = self._post(dataset_id, body)
        metadata = response_metadata(response)
        try:
            data = response.json()
        except ValueError as exc:  # json.JSONDecodeError and UnicodeDecodeError
            raise UnexpectedResponseError(
                f"Response from dataset {dataset_id} (HTTP {response.status_code}) "
                "is not valid JSON",
                metadata=metadata,
            ) from exc
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise UnexpectedResponseError(
                f"Expected a JSON list of objects from dataset {dataset_id}, "
                f"got {type(data).__name__}",
                metadata=metadata,
            )
        return QueryResult(rows=data, metadata=metadata)

    def iter_pages(self, dataset_id: str, soql: str, page_size: int) -> Iterator[list[Row]]:
        """Yield pages until a page has fewer rows than page_size.

        The query needs an explicit ORDER BY: SODA results have no implicit order, so paging
        without one is not stable.

        A short or empty page can also come from a lagging backend copy, so it does not prove
        the end of the data (#26). Callers must verify the total, for example against a
        count(*) query, as download_sample does.
        """
        validate_dataset_id(dataset_id)
        if page_size < 1:
            raise ValueError("page_size must be at least 1")
        page_number = 1
        while True:
            rows = self.query(dataset_id, soql, page_number, page_size)
            if rows:
                yield rows
            if len(rows) < page_size:
                return
            page_number += 1

    def _post(self, dataset_id: str, body: dict[str, Any]) -> httpx.Response:
        path = f"/api/v3/views/{dataset_id}/query.json"
        for attempt in range(1, self._max_attempts + 1):
            is_last = attempt == self._max_attempts
            try:
                response = self._client.post(path, json=body)
            except httpx.TransportError as exc:
                if is_last:
                    raise
                delay = backoff_delay(attempt)
                logger.warning(
                    "%s on attempt %d/%d, retrying in %.1f s",
                    type(exc).__name__,
                    attempt,
                    self._max_attempts,
                    delay,
                )
            else:
                if response.is_success:
                    return response
                if response.status_code not in RETRY_STATUS_CODES or is_last:
                    raise status_error(response, dataset_id)
                retry_after = retry_after_seconds(response)
                if retry_after is not None and retry_after > MAX_RETRY_AFTER_SECONDS:
                    raise RetryAfterTooLongError(
                        f"HTTP {response.status_code} from dataset {dataset_id}: "
                        f"Retry-After of {retry_after:g} s exceeds the "
                        f"{MAX_RETRY_AFTER_SECONDS:g} s limit; not retrying",
                        request=response.request,
                        response=response,
                    )
                delay = retry_after if retry_after is not None else backoff_delay(attempt)
                logger.warning(
                    "HTTP %d on attempt %d/%d, retrying in %.1f s",
                    response.status_code,
                    attempt,
                    self._max_attempts,
                    delay,
                )
            self._sleep(delay)
        raise RuntimeError("unreachable: the retry loop always returns or raises")
