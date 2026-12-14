"""The two client modes must agree on when it is safe to repeat a request."""

from __future__ import annotations

import asyncio
import secrets
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from bycrawl import _http
from bycrawl._exceptions import APIError, ByCrawlError, RateLimitError, ServerError
from bycrawl._exceptions import TimeoutError as ClientTimeout
from bycrawl._resource import APIResource, AsyncAPIResource


@pytest.fixture(params=["sync", "async"])
def client_mode(request, monkeypatch):
    delays = []
    monkeypatch.setattr(time, "sleep", Mock(side_effect=delays.append))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=delays.append))
    monkeypatch.setattr(_http, "_backoff_delay", lambda _attempt: 0.1)
    calls = []
    queued = []

    def handle(req):
        calls.append(req)
        if not queued:
            raise AssertionError("Unexpected request")
        outcome = queued.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def invoke(*outcomes, method="GET", pages=False, initial=None, retries=2):
        queued.extend(outcomes)
        options = dict(base_url="https://example.invalid", transport=httpx.MockTransport(handle))
        url = "/example"
        if request.param == "sync":
            with httpx.Client(**options) as http:
                transport = _http.SyncTransport(
                    api_key=secrets.token_hex(), http_client=http, max_retries=retries
                )
                if pages:
                    return list(APIResource(transport)._paginate(url, params=initial or {}))
                return transport.request(method, url).data
        async with httpx.AsyncClient(**options) as http:
            async_transport = _http.AsyncTransport(
                api_key=secrets.token_hex(), http_client=http, max_retries=retries
            )
            if pages:
                it = AsyncAPIResource(async_transport)._paginate(url, params=initial or {})
                return [row async for row in it]
            return (await async_transport.request(method, url)).data

    return SimpleNamespace(invoke=invoke, calls=calls, delays=delays)


def ok():
    return httpx.Response(200, json={"ok": True})


@pytest.mark.parametrize(
    ("detail", "reason"),
    [
        ("Credit limit exceeded.", "account"),
        ("API key credit limit reached.", "key"),
    ],
)
async def test_credit_denial_is_not_a_temporary_rate_limit(client_mode, detail, reason):
    refusal = httpx.Response(429, json={"detail": detail}, headers={"Retry-After": "2"})
    with pytest.raises(RateLimitError) as error:
        await client_mode.invoke(refusal, ok())
    assert str(error.value) == detail and error.value.body == {"detail": detail}
    assert error.value.reason == reason and error.value.retry_after is None
    assert len(client_mode.calls) == 1 and not client_mode.delays


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Credit-Cost": "4"},
        {"X-Credit-Cost": "0", "X-Credit-Refund-Status": "unconfirmed"},
        {"X-Credit-Cost": "0", "X-Credit-Request-Id": "receipt"},
        {"X-Credit-Cost": "malformed"},
    ],
)
async def test_avoid_replaying_uncertain_or_previously_metered_requests(client_mode, headers):
    response = httpx.Response(502, json={"detail": "Upstream provider error"}, headers=headers)
    with pytest.raises(ServerError) as error:
        await client_mode.invoke(response, ok())
    assert error.value.refund_unconfirmed == ("X-Credit-Refund-Status" in headers)
    assert len(client_mode.calls) == 1 and not client_mode.delays


async def test_ambiguous_429_never_claims_a_credit_denial(client_mode):
    response = httpx.Response(
        429, json={"detail": "Credit limit exceeded."}, headers={"X-Credit-Cost": "0"}
    )
    with pytest.raises(RateLimitError) as error:
        await client_mode.invoke(response, ok())
    assert error.value.reason == "unknown"
    assert len(client_mode.calls) == 1 and not client_mode.delays


@pytest.mark.parametrize("value", ["NaN", "inf", "1e5", "-3", "abc", "0.5", "5" * 500])
async def test_invalid_retry_after_uses_typed_failure(client_mode, value):
    response = httpx.Response(
        429, json={"detail": "Rate limit exceeded."}, headers={"Retry-After": value}
    )
    with pytest.raises(RateLimitError) as error:
        await client_mode.invoke(response, ok())
    assert error.value.retry_after is None and error.value.reason == "rate"
    assert len(client_mode.calls) == 1 and not client_mode.delays


async def test_do_not_sleep_indefinitely_or_retry_early(client_mode):
    response = httpx.Response(
        429, json={"detail": "Rate limit exceeded."}, headers={"Retry-After": "3600"}
    )
    with pytest.raises(RateLimitError) as error:
        await client_mode.invoke(response, ok())
    assert error.value.retry_after == 3600 and error.value.reason == "rate"
    assert len(client_mode.calls) == 1 and not client_mode.delays


@pytest.mark.parametrize("status", [429, 503])
async def test_temporary_conditions_respect_server_delay(client_mode, status):
    response = httpx.Response(
        status, json={"detail": "Rate limit exceeded."}, headers={"Retry-After": "3"}
    )
    assert await client_mode.invoke(response, ok()) == {"ok": True}
    assert len(client_mode.calls) == 2 and client_mode.delays == [3]


async def test_http_date_retry_after(client_mode, monkeypatch):
    current = datetime(2026, 12, 14, tzinfo=timezone.utc)
    monkeypatch.setattr(_http, "datetime", SimpleNamespace(now=lambda tz: current))
    then = current + timedelta(seconds=5)
    response = httpx.Response(429, headers={"Retry-After": format_datetime(then, usegmt=True)})
    assert await client_mode.invoke(response, ok()) == {"ok": True}
    assert len(client_mode.calls) == 2 and client_mode.delays == [5]


async def test_credit_detail_overrides_generic_error(client_mode):
    response = httpx.Response(
        429,
        json={"error": "Too Many Requests", "detail": "API key credit limit reached."},
        headers={"Retry-After": "1"},
    )
    with pytest.raises(RateLimitError) as caught:
        await client_mode.invoke(response, ok())
    assert caught.value.reason == "key" and caught.value.retry_after is None
    assert len(client_mode.calls) == 1


async def test_rate_limit_is_retryable_without_a_hint_only_when_known(client_mode):
    rate = httpx.Response(429, json={"detail": "Rate limit exceeded."})
    ambiguous = httpx.Response(429, json={"detail": "Unknown limit"})
    with pytest.raises(RateLimitError) as caught:
        await client_mode.invoke(rate, ambiguous, ok())
    assert caught.value.reason == "unknown" and client_mode.delays == [0.1]
    assert len(client_mode.calls) == 2


async def test_max_retries_zero_keeps_the_server_hint_and_error(client_mode):
    with pytest.raises(ServerError) as error:
        await client_mode.invoke(
            httpx.Response(503, headers={"Retry-After": "2"}), ok(), retries=0
        )
    assert error.value.retry_after == 2 and len(client_mode.calls) == 1
    assert not client_mode.delays


async def test_cancellation_does_not_issue_more_requests(client_mode):
    with pytest.raises(asyncio.CancelledError):
        await client_mode.invoke(asyncio.CancelledError(), ok())
    assert len(client_mode.calls) == 1 and not client_mode.delays


@pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
async def test_non_read_is_not_replayed(client_mode, method):
    with pytest.raises(ServerError):
        await client_mode.invoke(httpx.Response(503), ok(), method=method)
    assert len(client_mode.calls) == 1 and not client_mode.delays


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.WriteTimeout])
async def test_uncertain_timeout_not_retried(client_mode, error):
    with pytest.raises(ClientTimeout):
        await client_mode.invoke(error("ambiguous"), ok())
    assert len(client_mode.calls) == 1 and not client_mode.delays


async def test_read_can_still_recover_before_sending(client_mode):
    result = await client_mode.invoke(httpx.ConnectTimeout("no connection"), ok())
    assert result == {"ok": True} and len(client_mode.calls) == 2


async def test_preserves_error_shape_with_non_object_body(client_mode):
    with pytest.raises(APIError) as error:
        await client_mode.invoke(httpx.Response(422, json=["unknown"]))
    assert error.value.status_code == 422 and error.value.body is None


def listing(more, cursor, value=1):
    return httpx.Response(200, json={"items": [value], "cursor": cursor, "hasMore": more})


@pytest.mark.parametrize("tokens", [["one", "one"], ["a", "b", "a"], [2, "2"]])
async def test_cursor_cycle_stops_before_another_read(client_mode, tokens):
    with pytest.raises(ByCrawlError, match="cursor"):
        await client_mode.invoke(
            *(listing(True, token) for token in tokens), listing(False, None), pages=True
        )
    assert len(client_mode.calls) == len(tokens)


async def test_initial_cursor_cannot_repeat(client_mode):
    with pytest.raises(ByCrawlError, match="cursor"):
        await client_mode.invoke(
            listing(True, "abc"), listing(False, None), pages=True, initial={"cursor": "abc"}
        )
    assert len(client_mode.calls) == 1


@pytest.mark.parametrize("token", [" ", {}, True, [], None])
async def test_unusable_next_token_is_not_an_empty_terminal_page(client_mode, token):
    with pytest.raises(ByCrawlError, match="cursor"):
        await client_mode.invoke(listing(True, token), listing(False, None), pages=True)
    assert len(client_mode.calls) == 1


async def test_numeric_zero_and_string_flags(client_mode):
    items = await client_mode.invoke(
        listing(1, 0), listing("0", 9, 2), listing(False, None, 3), pages=True
    )
    assert items == [1, 2]
    assert [req.url.params.get("cursor") for req in client_mode.calls] == [None, "0"]
