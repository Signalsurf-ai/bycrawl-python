"""Exercise real Threads posts and search metadata through both SDK transports."""

from __future__ import annotations

import json
from inspect import isawaitable

import httpx
import pytest
from pydantic import ValidationError

from bycrawl import APIResponse, ByCrawlError
from bycrawl._types import ThreadsPost, ThreadsUser

ROW = {
    "id": "987",
    "code": "Example_1",
    "canonicalId": "Example_1",
    "dedupKey": "threads:post:Example_1",
    "text": "Example post",
    "user": {"username": "example"},
    "media": [],
    "views": None,
    "stats": dict.fromkeys(["likes", "replies", "quotes", "reposts", "shares"]),
    "isReply": None,
}
INFO = {"partial": False, "requestedCount": 2, "returnedCount": 1, "reason": None}
PARTIAL = {**INFO, "partial": True, "reason": "incomplete_results"}
HEADERS = {"x-ratelimit-remaining": "29", "x-credit-remaining": "510", "x-credit-used": "20"}


@pytest.fixture(params=["client", "async_client"])
async def call(request, mock_api):
    client = request.getfixturevalue(request.param)

    async def send(payload, path="/posts/search", headers=HEADERS, **params):
        route = mock_api.get("/threads" + path).mock(
            return_value=httpx.Response(200, content=json.dumps(payload), headers=headers)
        )
        try:
            if path == "/posts/search":
                value = client.threads.search_posts("example", count=2, **params)
            elif path == "/posts":
                value = client.threads.get_posts(["Example_1"])
            elif path == "/users/example":
                value = client.threads.get_user("example")
            else:
                value = client.threads.get_post("Example_1")
            return await value if isawaitable(value) else value
        finally:
            assert route.call_count == 1
            if path == "/posts/search":
                assert dict(route.calls[0].request.url.params) == {
                    "q": "example", "count": "2", **params,
                }

    try:
        yield send
    finally:
        close = client.close()
        if isawaitable(close):
            await close


@pytest.mark.parametrize("summary", [INFO, PARTIAL])
async def test_public_search_and_optional_counts(call, summary):
    result = await call(
        {"posts": [ROW], "search": {**summary, "provider": "internal"}}, search_type="recent"
    )
    assert isinstance(result, APIResponse)
    assert result.success is True and result.queued is False
    assert result.rate_limit.remaining == 29
    assert (result.credit.remaining, result.credit.used) == (510, 20)
    assert result.search.model_dump(by_alias=True) == summary
    assert result.search.partial is summary["partial"]
    post, = result.data
    assert isinstance(post, ThreadsPost)
    assert (post.canonical_id, post.dedup_key) == ("Example_1", "threads:post:Example_1")
    assert post.canonicalId == post.canonical_id and post.dedupKey == post.dedup_key
    assert post.user.id is None and post.user.username == "example"
    assert post.is_reply is None and post.views is None
    assert post.stats.model_dump() == ROW["stats"]


@pytest.mark.parametrize("path", ["/posts", "/posts/Example_1"])
async def test_batch_and_detail_do_not_invent_counts(call, path):
    row = {**ROW, "user": {"id": "45", "username": "example", "isVerified": None},
           "stats": {"likes": 0, "quotes": None, "shares": 8}, "isReply": False}
    result = await call([row] if path == "/posts" else row, path)
    post = result.data[0] if path == "/posts" else result.data
    assert post.stats.likes == 0 and post.stats.shares == 8
    assert post.stats.quotes is None and post.stats.replies is None
    assert post.is_reply is False
    assert isinstance(post.user, ThreadsUser)
    assert post.user.id == "45" and post.user.is_verified is None


async def test_verified_username_can_lack_a_numeric_profile_id(call):
    user = {"id": None, "username": "example", "isVerified": None, "followerCount": 0}
    result = await call(user, "/users/example")
    assert result.success and result.credit.used == 20
    assert result.data.id is None and result.data.is_verified is None
    assert result.data.username == "example" and result.data.follower_count == 0


async def test_profile_requires_id_field_even_if_null(call):
    with pytest.raises(ByCrawlError):
        await call({"username": "example"}, "/users/example")
    with pytest.raises(ValidationError):
        ThreadsUser.model_validate({"username": "example"})


@pytest.mark.parametrize("wrap", [
    lambda rows: rows,
    lambda rows: {"data": rows},
    lambda rows: {"posts": rows},
    lambda rows: {"data": {"posts": rows}, "success": True},
])
async def test_legacy_lists_have_unknown_coverage(call, wrap):
    result = await call(wrap([{"id": "2", "text": "old"}]))
    assert result.data[0].id == "2"
    assert result.data[0].canonical_id is None and result.data[0].dedup_key is None
    assert result.search is None


@pytest.mark.parametrize("payload", [
    {"data": {"posts": [], "search": {**PARTIAL, "returnedCount": 0}}},
    {"posts": [], "search": {**PARTIAL, "returnedCount": 0}},
    {"data": [], "search": {**PARTIAL, "returnedCount": 0}},
])
async def test_partial_empty_search_is_visible(call, payload):
    result = await call(payload)
    assert result.data == [] and result.success and not result.queued
    assert result.search.partial is True
    assert result.search.reason == "incomplete_results"
    assert result.search.requested_count == 2 and result.search.returned_count == 0


@pytest.mark.parametrize("payload", [
    {"queued": True, "data": [ROW]},
    {"queued": True, "posts": []},
    {"success": False, "data": []},
    {"ok": False, "posts": [ROW]},
    {"error": "unavailable", "data": [ROW]},
])
async def test_pending_or_failed_search_has_no_usable_results(call, payload):
    result = await call(payload)
    assert result.queued is payload.get("queued", False)
    assert result.queued or not result.success
    assert result.data is None and result.search is None
    assert result.error == payload.get("error")
    assert result.credit.used == 20


@pytest.mark.parametrize("payload", [
    None, "bad", {}, {"items": []}, {"posts": None}, {"posts": "bad"},
    {"data": None}, {"data": [], "posts": [ROW]},
    {"posts": [ROW] * 3}, {"posts": [None]}, {"posts": [{}]},
    {"posts": [{"id": " "}]}, {"posts": [{"id": "ok", "user": {"id": "x"}}]},
    {"posts": [{"id": "ok", "stats": {"likes": "PRIVATE_CONTENT"}}]},
    {"posts": [{"id": "ok", "error": "PRIVATE_CONTENT"}]},
    {"posts": [{"id": "ok", "success": False}]},
    {"posts": [], "warning": "PRIVATE_CONTENT"},
    {"posts": [], "statusCode": 503}, {"posts": [], "queued": "unknown"},
    {"posts": [], "error": {"message": "PRIVATE_CONTENT"}},
    {"posts": [], "success": True, "error": "failed"},
    {"posts": [], "success": True, "ok": False},
    {"data": {"posts": [], "error": "PRIVATE_CONTENT"}},
    {"data": {"posts": [], "queued": True}},
    {"data": {"posts": [], "search": INFO}, "search": PARTIAL},
])
async def test_invalid_search_does_not_expose_input(call, payload):
    with pytest.raises(ByCrawlError, match="Threads") as ex:
        await call(payload)
    assert "PRIVATE_CONTENT" not in str(ex.value)


@pytest.mark.parametrize("change", [
    {"partial": "false"}, {"partial": 0}, {"partial": True}, {"requestedCount": True},
    {"requestedCount": 0}, {"requestedCount": 1}, {"requestedCount": 201},
    {"returnedCount": True}, {"returnedCount": -1}, {"returnedCount": 0},
    {"returnedCount": 3}, {"reason": "incomplete_results"}, {"reason": "PRIVATE_CONTENT"},
])
async def test_invalid_search_counts_are_not_silently_accepted(call, change):
    with pytest.raises(ByCrawlError, match="Threads") as ex:
        await call({"posts": [ROW], "search": {**INFO, **change}})
    assert "PRIVATE_CONTENT" not in str(ex.value)


async def test_malformed_header_is_redacted(call):
    with pytest.raises(ByCrawlError, match="Threads") as ex:
        await call({"posts": []}, headers={"x-credit-used": "PRIVATE_CONTENT"})
    assert "PRIVATE_CONTENT" not in str(ex.value)


@pytest.mark.parametrize("sdk", ["client", "async_client"])
@pytest.mark.parametrize("count", ["2", "0002", 2])
async def test_numeric_count_is_normalized_before_charging(sdk, count, request, mock_api):
    client = request.getfixturevalue(sdk)
    route = mock_api.get("/threads/posts/search").mock(
        return_value=httpx.Response(200, json={"posts": [ROW], "search": INFO})
    )
    try:
        call = client.threads.search_posts("example", count=count)
        value = await call if isawaitable(call) else call
        assert value.search.requested_count == 2
        assert route.call_count == 1
        assert route.calls[0].request.url.params["count"] == "2"
    finally:
        close = client.close()
        if isawaitable(close):
            await close


@pytest.mark.parametrize("sdk", ["client", "async_client"])
@pytest.mark.parametrize("params", [
    {"count": True}, {"count": 0}, {"count": "0"}, {"count": "10x"},
    {"count": 26}, {"count": 26, "search_type": "top"}, {"count": 201, "search_type": "recent"},
    {"count": -1}, {"count": 1.5}, {"count": "1" * 5000},
    {"cursor": "next"}, {"search_type": "invalid"}, {"q": ""}, {"q": " \t "},
])
async def test_bad_search_options_never_dispatch(sdk, params, request, mock_api):
    client = request.getfixturevalue(sdk)
    try:
        with pytest.raises(ValueError):
            value = client.threads.search_posts(**{"q": "example", **params})
            if isawaitable(value):
                await value
        assert mock_api.calls.call_count == 0
    finally:
        close = client.close()
        if isawaitable(close):
            await close


@pytest.mark.parametrize("sdk", ["client", "async_client"])
@pytest.mark.parametrize("sort,count", [(None, None), ("top", 25), ("recent", 200)])
async def test_gateway_search_limits(sdk, sort, count, request, mock_api):
    client = request.getfixturevalue(sdk)
    expected = count if count is not None else 10
    page = {"posts": [ROW], "search": {**INFO, "requestedCount": expected}}
    route = mock_api.get("/threads/posts/search").mock(return_value=httpx.Response(200, json=page))
    try:
        value = client.threads.search_posts("example", count=count, search_type=sort)
        result = await value if isawaitable(value) else value
        assert result.search.requested_count == expected
        params = {"q": "example"}
        if sort is not None:
            params.update(count=str(count), search_type=sort)
        assert route.call_count == 1
        assert dict(route.calls[0].request.url.params) == params
    finally:
        close = client.close()
        if isawaitable(close):
            await close
