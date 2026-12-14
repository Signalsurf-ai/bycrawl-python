"""
HTTP Transport Layer

Provides SyncTransport and AsyncTransport that wrap httpx clients with:
- API key authentication (x-api-key header)
- Automatic retry with exponential backoff + jitter
- Consistent error mapping to ByCrawl exceptions
- ResponseWrapper with headers for rate limit / credit parsing
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from loguru import logger

from ._exceptions import (
    APIError,
    AuthenticationError,
    ByCrawlError,
    ConnectionError,
    NotFoundError,
    PermissionError,
    RateLimitError,
    ServerError,
    TimeoutError,
)

DEFAULT_BASE_URL = "https://api.bycrawl.com"
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_RETRIES = 2
SDK_VERSION = "0.6.0"

_READ_METHODS = {"GET", "HEAD"}
_MAX_DELAY = 8.0
_CREDIT_HEADERS = ("x-credit-cost", "x-credit-request-id", "x-credit-refund-status")
_LIMIT_REASONS = {
    "Credit limit exceeded.": "account",
    "API key credit limit reached.": "key",
    "Rate limit exceeded.": "rate",
}
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def _user_agent() -> str:
    return f"bycrawl-python/{SDK_VERSION}"


def _make_headers(api_key: str) -> dict[str, str]:
    return {
        "x-api-key": api_key,
        "User-Agent": _user_agent(),
        "Accept": "application/json",
    }


def _backoff_delay(attempt: int, base: float = 0.5, max_delay: float = _MAX_DELAY) -> float:
    """Exponential backoff with full jitter."""
    delay = min(base * (2**attempt), max_delay)
    return random.uniform(0, delay)  # noqa: S311


@dataclass
class ResponseWrapper:
    """Wraps an HTTP response with parsed JSON body and raw headers."""

    status_code: int
    data: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)


def _retry_after(raw: str | None) -> float | None:
    """Parse delay seconds or an HTTP date without trusting arbitrary floats."""
    if not raw:
        return None
    value = raw.strip()
    if value.isascii() and value.isdecimal():
        return float(value) if len(value) <= 10 else None
    try:
        end = parsedate_to_datetime(value)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        return max(0.0, (end - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _error(response: httpx.Response) -> APIError:
    """Preserve the error type even if the body or rate-limit hints are malformed."""
    status = response.status_code
    try:
        decoded = response.json()
    except (ValueError, RecursionError):
        decoded = None
    body = decoded if isinstance(decoded, dict) else None
    detail = (body or {}).get("detail")
    error = (body or {}).get("error")
    message = error if isinstance(error, str) and error else detail
    if status == 429:
        # Gateways can include both a generic error and a specific detail.
        # A credit refusal in either field always stops automatic retries.
        for value in (detail, error):
            if isinstance(value, str) and _LIMIT_REASONS.get(value) in ("account", "key"):
                message = value
                break
    if not isinstance(message, str) or not message:
        message = response.reason_phrase or f"HTTP {status}"
    headers = response.headers
    common: dict[str, Any] = {
        "body": body,
        "refund_unconfirmed": headers.get("x-credit-refund-status", "").lower() == "unconfirmed",
        "retry_after": _retry_after(headers.get("retry-after")),
    }
    if status == 401:
        return AuthenticationError(message, **common)
    if status == 403:
        return PermissionError(message, **common)
    if status == 404:
        return NotFoundError(message, **common)
    if status == 429:
        reason = "unknown"
        if not any(header in headers for header in _CREDIT_HEADERS):
            reason = _LIMIT_REASONS.get(message, "unknown")
        if reason in ("account", "key"):
            common["retry_after"] = None
        return RateLimitError(message, reason=reason, **common)
    if 500 <= status < 600:
        return ServerError(message, status_code=status, **common)
    return APIError(message, status_code=status, **common)


def _raise_for_status(response: httpx.Response) -> None:
    if not response.is_success:
        raise _error(response)


def _response_delay(
    method: str, response: httpx.Response, attempt: int, max_retries: int
) -> float | None:
    """Return on success, delay an eligible read or raise the original typed error."""
    if response.is_success:
        return None
    error = _error(response)
    if (
        method.upper() not in _READ_METHODS
        or attempt >= max_retries
        or response.status_code not in _RETRYABLE_STATUS_CODES
        or any(key in response.headers for key in _CREDIT_HEADERS)
    ):
        raise error
    if isinstance(error, RateLimitError):
        if error.reason in ("account", "key"):
            raise error
        if error.reason == "unknown" and error.retry_after is None:
            raise error
    # Leave long waits to the caller. Never truncate a delay and retry early.
    if "retry-after" in response.headers and (
        error.retry_after is None or error.retry_after > _MAX_DELAY
    ):
        raise error
    return max(_backoff_delay(attempt), error.retry_after or 0.0)


def _wrap_success(response: httpx.Response) -> ResponseWrapper:
    try:
        data = response.json()
    except (ValueError, RecursionError) as exc:
        raise APIError("Invalid JSON response", status_code=502) from exc
    return ResponseWrapper(
        status_code=response.status_code,
        data=data,
        headers=dict(response.headers),
    )


class SyncTransport:
    """Synchronous HTTP transport with retry logic."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        http_client: httpx.Client | None = None,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be nonnegative")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._client = http_client or httpx.Client(
            base_url=self._base_url,
            headers=_make_headers(api_key),
            timeout=timeout,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> ResponseWrapper:
        """Make an HTTP request with retry logic. Returns ResponseWrapper."""
        if params:
            params = {k: v for k, v in params.items() if v is not None}

        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.request(
                    method,
                    path,
                    params=params,
                    json=json,
                    headers=headers,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if method.upper() not in _READ_METHODS or attempt >= self._max_retries:
                    raise ConnectionError("Could not connect to ByCrawl") from exc
                delay = _backoff_delay(attempt)
            except httpx.TimeoutException as exc:
                # A write or read timeout can follow a committed, billable request.
                raise TimeoutError("Request timed out. Check usage before retrying.") from exc
            except ByCrawlError:
                raise
            except Exception as exc:
                raise ByCrawlError("Request failed") from exc
            else:
                wait = _response_delay(method, response, attempt, self._max_retries)
                if wait is None:
                    return _wrap_success(response)
                delay = wait
            logger.warning("Retrying read after {:.2f}s (attempt {})", delay, attempt + 1)
            time.sleep(delay)

        raise ConnectionError("Request failed after retries")

    def close(self) -> None:
        self._client.close()


class AsyncTransport:
    """Asynchronous HTTP transport with retry logic."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be nonnegative")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._client = http_client or httpx.AsyncClient(
            base_url=self._base_url,
            headers=_make_headers(api_key),
            timeout=timeout,
        )

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> ResponseWrapper:
        """Make an async HTTP request with retry logic. Returns ResponseWrapper."""
        import asyncio

        if params:
            params = {k: v for k, v in params.items() if v is not None}

        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.request(
                    method,
                    path,
                    params=params,
                    json=json,
                    headers=headers,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if method.upper() not in _READ_METHODS or attempt >= self._max_retries:
                    raise ConnectionError("Could not connect to ByCrawl") from exc
                delay = _backoff_delay(attempt)
            except httpx.TimeoutException as exc:
                # A write or read timeout can follow a committed, billable request.
                raise TimeoutError("Request timed out. Check usage before retrying.") from exc
            except ByCrawlError:
                raise
            except Exception as exc:
                raise ByCrawlError("Request failed") from exc
            else:
                wait = _response_delay(method, response, attempt, self._max_retries)
                if wait is None:
                    return _wrap_success(response)
                delay = wait
            logger.warning("Retrying read after {:.2f}s (attempt {})", delay, attempt + 1)
            await asyncio.sleep(delay)

        raise ConnectionError("Request failed after retries")

    async def close(self) -> None:
        await self._client.aclose()
