"""Exercise the public TikTok response shapes through both SDK transports."""

from __future__ import annotations

from inspect import isawaitable

import httpx
import pytest

from bycrawl import ByCrawlError
from bycrawl._types import TikTokVideo

VIDEO = {
    "id": "7617913537561693470",
    "author": "public_handle",
    "authorId": "928",
    "music": "Example soundtrack",
    "createdAt": "2026-12-01T11:04:01Z",
    "description": "Public clip",
    "duration": 6.5,
    "thumbnail": "https://example.org/cover.jpg",
    "url": "https://www.tiktok.com/@public_handle/video/7617913537561693470",
    "likes": 3,
    "extraField": "keep",
}
LEGACY = {
    "id": "legacy",
    "author": {"username": "public_handle"},
    "music": {"title": "Example track"},
    "videoUrl": "https://example.org/clip",
}
USER = {"username": "public_handle", "displayName": "Example"}
ROUTE = "/tiktok/users/public_handle/videos"
DETAIL = "/tiktok/videos/" + VIDEO["id"]
HEADERS = {
    "x-ratelimit-limit": "40",
    "x-ratelimit-remaining": "29",
    "x-credit-remaining": "510",
    "x-credit-used": "20",
}


@pytest.fixture(params=["client", "async_client"])
async def invoke(request, mock_api):
    sdk = request.getfixturevalue(request.param)

    async def send(payload, *, detail=False):
        route = mock_api.get(DETAIL if detail else ROUTE).mock(
            return_value=httpx.Response(200, json=payload, headers=HEADERS)
        )
        try:
            operation = (
                sdk.tiktok.get_video(VIDEO["id"])
                if detail
                else sdk.tiktok.get_user_videos("public_handle", count=2)
            )
            return await operation if isawaitable(operation) else operation
        finally:
            assert route.call_count == 1
            params = dict(route.calls[0].request.url.params)
            assert params == ({} if detail else {"count": "2"})

    try:
        yield send
    finally:
        close = sdk.close()
        if isawaitable(close):
            await close


def check_meta(result):
    assert result.rate_limit.limit == 40
    assert result.rate_limit.remaining == 29
    assert result.credit.remaining == 510
    assert result.credit.used == 20


@pytest.mark.parametrize("wrapped", [False, True])
async def test_real_listing(invoke, wrapped):
    body = {**USER, "videos": [VIDEO, LEGACY]}
    result = await invoke({"data": body, "success": True} if wrapped else body)
    assert result.success and not result.queued
    check_meta(result)
    assert isinstance(result.data, list)
    assert [item.id for item in result.data] == [VIDEO["id"], LEGACY["id"]]
    first, second = result.data
    assert isinstance(first, TikTokVideo)
    assert first.author == "public_handle"
    assert first.created_at == VIDEO["createdAt"]
    assert first.duration == 6.5
    assert first.music == VIDEO["music"]
    assert first.author_id == VIDEO["authorId"]
    assert first.thumbnail == VIDEO["thumbnail"]
    assert first.url == VIDEO["url"] and first.likes == VIDEO["likes"]
    assert first.model_extra["extraField"] == "keep"
    assert second.author == LEGACY["author"] and second.music == LEGACY["music"]
    assert second.video_url == LEGACY["videoUrl"]


@pytest.mark.parametrize("body", [[], {"videos": []}, {"data": []}, {"data": {"videos": []}}])
async def test_valid_empty_lists(invoke, body):
    result = await invoke(body)
    assert result.success and result.data == []
    check_meta(result)


@pytest.mark.parametrize("body", [[LEGACY], {"data": [LEGACY]}])
async def test_legacy_lists(invoke, body):
    result = await invoke(body)
    assert isinstance(result.data[0], TikTokVideo)
    assert result.data[0].author == LEGACY["author"]
    check_meta(result)


@pytest.mark.parametrize("payload", [VIDEO, {"data": VIDEO}])
async def test_single_video(invoke, payload):
    result = await invoke(payload, detail=True)
    assert isinstance(result.data, TikTokVideo)
    assert result.data.id == VIDEO["id"]
    assert result.data.author == VIDEO["author"]
    assert result.data.music == VIDEO["music"]
    check_meta(result)


@pytest.mark.parametrize("detail", [True, False])
@pytest.mark.parametrize(
    "payload",
    [
        {"data": None, "queued": True},
        {"data": {"unprocessed": True}, "queued": True},
        {"success": False, "data": None, "error": "unavailable"},
        {"error": "unavailable"},
    ],
)
async def test_preserve_non_result_status(invoke, detail, payload):
    result = await invoke(payload, detail=detail)
    assert result.data is None
    assert result.queued == payload.get("queued", False)
    assert result.success is result.queued
    assert result.error == payload.get("error")
    check_meta(result)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"username": "other", "videos": [VIDEO]},
        [VIDEO, VIDEO],
        {"videos": [VIDEO, VIDEO, LEGACY]},
        [{"id": " v "}],
        [{"id": "v", "errors": ["failed"]}],
        {"data": None},
        {"videos": None},
        {"videos": "broken"},
        {"videos": {}},
        {"videos": [VIDEO, None]},
        [LEGACY, {}],
        [{"id": " "}],
        [{"id": "v", "error": "failed"}],
        [{"id": "v", "author": ["private-payload-example"]}],
        {"videos": [{"id": "v", "music": ["private-payload-example"]}]},
    ],
)
async def test_reject_malformed_lists_without_exposing_rows(invoke, body):
    with pytest.raises(ByCrawlError, match="^Invalid TikTok video") as exc:
        await invoke(body)
    assert "private-payload-example" not in str(exc.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"id": "other"},
        {},
        {"data": None},
        [VIDEO],
        {**VIDEO, "music": ["private-payload-example"]},
    ],
)
async def test_invalid_detail_cannot_return_a_different_video(invoke, payload):
    with pytest.raises(ByCrawlError, match="^Invalid TikTok video") as exc:
        await invoke(payload, detail=True)
    assert "private-payload-example" not in str(exc.value)


@pytest.mark.parametrize("count", [0, -1, True, 1.5, "2", 51])
async def test_count_rejected_before_request(mock_api, client, async_client, count):
    with client, pytest.raises(ValueError, match="integer"):
        client.tiktok.get_user_videos("public_handle", count=count)
    async with async_client:
        with pytest.raises(ValueError, match="integer"):
            await async_client.tiktok.get_user_videos("public_handle", count=count)
    assert not mock_api.calls


@pytest.mark.parametrize("count", [1, 50, None])
async def test_valid_count_reaches_the_gateway(mock_api, client, async_client, count):
    route = mock_api.get(ROUTE).mock(return_value=httpx.Response(200, json={"videos": []}))
    with client:
        assert client.tiktok.get_user_videos("public_handle", count=count).data == []
    async with async_client:
        result = await async_client.tiktok.get_user_videos("public_handle", count=count)
        assert result.data == []
    assert route.call_count == 2
    for call in route.calls:
        assert dict(call.request.url.params) == ({} if count is None else {"count": str(count)})


@pytest.mark.parametrize("detail", [True, False])
@pytest.mark.parametrize(
    "flags",
    [
        {"ok": False},
        {"success": False},
        {"error": "unavailable"},
        {"errors": ["failed"]},
        {"warning": "failed"},
        {"statusCode": 400},
        {"status_code": "503"},
    ],
)
@pytest.mark.parametrize("envelope", [False, True])
async def test_failure_states_override_plausible_video_data(invoke, detail, flags, envelope):
    body = VIDEO if detail else {"videos": [VIDEO]}
    payload = {"data": body, **flags} if envelope else {**body, **flags}
    result = await invoke(payload, detail=detail)
    assert result.data is None and not result.success and not result.queued
    if "error" in flags:
        assert result.error == "unavailable"
    check_meta(result)


@pytest.mark.parametrize("detail", [False, True])
async def test_queued_raw_payload_does_not_count_as_a_result(invoke, detail):
    body = VIDEO if detail else {"videos": []}
    result = await invoke({**body, "queued": True}, detail=detail)
    assert result.queued and result.data is None
    check_meta(result)


@pytest.mark.parametrize("detail", [False, True])
@pytest.mark.parametrize("attr", ["success", "ok", "error", "queued", "statusCode"])
async def test_invalid_envelope_flags_are_redacted(invoke, detail, attr):
    body = VIDEO if detail else [VIDEO]
    with pytest.raises(ByCrawlError, match="^Invalid TikTok video") as exc:
        await invoke({"data": body, attr: {"value": "private-payload-example"}}, detail=detail)
    assert "private-payload-example" not in str(exc.value)


@pytest.mark.parametrize(
    "flags",
    [
        {"success": True, "ok": False},
        {"status_code": "bad"},
        {"queued": True, "error": "bad"},
        {"success": None},
        {"ok": "unknown"},
        {"queued": 2},
    ],
)
async def test_contradictory_or_invalid_metadata(invoke, flags):
    with pytest.raises(ByCrawlError, match="^Invalid TikTok video"):
        await invoke({"data": [VIDEO], **flags})


@pytest.mark.parametrize(
    "flags",
    [
        {"ok": False},
        {"queued": True},
        {"status_code": "400"},
        {"error": "bad"},
    ],
)
async def test_inner_row_failures_do_not_validate_as_videos(invoke, flags):
    with pytest.raises(ByCrawlError, match="^Invalid TikTok video"):
        await invoke({"data": [{**VIDEO, **flags}]})
