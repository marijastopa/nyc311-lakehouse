"""Minimal client for the SODA3 query API of NYC Open Data (Socrata)."""

import logging
import math
import os
import time
from collections.abc import Callable, Iterator
from types import TracebackType
from typing import Any, Self

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://data.cityofnewyork.us"
APP_TOKEN_ENV = "NYC_OPEN_DATA_APP_TOKEN"  # noqa: S105 - variable name, not a secret

# Large pages are slow: in the first real download the first 10,000-row page took about 40 s
# and one request exceeded 60 s, so reads get far more time than connects.
DEFAULT_TIMEOUT = httpx.Timeout(120.0, connect=10.0)

RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 5
INITIAL_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 30.0

Row = dict[str, Any]


class MissingAppTokenError(RuntimeError):
    """No NYC Open Data app token is configured."""


class UnexpectedResponseError(RuntimeError):
    """The API returned a body that does not have the expected shape."""


def backoff_delay(attempt: int) -> float:
    """Delay before retrying after the given failed attempt (1-based): 1 s, 2 s, 4 s, ..."""
    return min(INITIAL_BACKOFF_SECONDS * 2 ** (attempt - 1), MAX_BACKOFF_SECONDS)


def retry_after_seconds(response: httpx.Response) -> float | None:
    """Numeric Retry-After header value, capped like the backoff. HTTP dates are ignored."""
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, MAX_BACKOFF_SECONDS)


class SodaClient:
    """Posts SoQL queries to the SODA3 query endpoint, with retries on transient errors.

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
        token = app_token if app_token is not None else os.environ.get(APP_TOKEN_ENV)
        if not token:
            raise MissingAppTokenError(
                f"{APP_TOKEN_ENV} is not set. Add it to .envrc.local and run `direnv allow`."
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
        body = {"query": soql, "page": {"pageNumber": page_number, "pageSize": page_size}}
        response = self._post(f"/api/v3/views/{dataset_id}/query.json", body)
        try:
            data = response.json()
        except ValueError as exc:  # json.JSONDecodeError and UnicodeDecodeError
            raise UnexpectedResponseError(
                f"Response from dataset {dataset_id} (HTTP {response.status_code}) "
                "is not valid JSON"
            ) from exc
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise UnexpectedResponseError(
                f"Expected a JSON list of objects from dataset {dataset_id}, "
                f"got {type(data).__name__}"
            )
        return data

    def iter_pages(self, dataset_id: str, soql: str, page_size: int) -> Iterator[list[Row]]:
        """Yield pages until a page has fewer rows than page_size.

        The query needs an explicit ORDER BY: SODA results have no implicit order, so paging
        without one is not stable.
        """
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

    def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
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
                if response.status_code not in RETRY_STATUS_CODES or is_last:
                    response.raise_for_status()
                    return response
                retry_after = retry_after_seconds(response)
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
