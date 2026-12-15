"""TikTok platform namespace."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

from pydantic import ValidationError

from .._exceptions import ByCrawlError
from .._resource import APIResource, AsyncAPIResource
from .._types import APIResponse, TikTokComment, TikTokUser, TikTokVideo


def _failed(raw: dict[str, Any]) -> bool:
    return bool(raw.get("error") or raw.get("errors") or raw.get("warning")) or any(
        raw.get(key) in (False, "false", "0") for key in ("success", "ok")
    )


def _video(raw: object) -> TikTokVideo:
    if not isinstance(raw, dict) or _failed(raw):
        raise ByCrawlError("Invalid TikTok video entry")
    try:
        video = TikTokVideo.model_validate(raw)
    except ValidationError:
        # Do not include input rows in errors shown by the SDK.
        raise ByCrawlError("Invalid TikTok video fields") from None
    if not video.id or video.id != video.id.strip():
        raise ByCrawlError("Invalid TikTok video ID")
    return video


def _video_detail(response: APIResponse[Any], video_id: str) -> APIResponse[TikTokVideo]:
    if response.queued or not response.success or response.error:
        return response.model_copy(update={"data": None})
    video = _video(response.data)
    if video.id != str(video_id):
        raise ByCrawlError("Invalid TikTok video ID for this request")
    return response.model_copy(update={"data": video})


def _user_videos(
    response: APIResponse[Any], username: str, count: int | None
) -> APIResponse[list[TikTokVideo]]:
    if response.queued or not response.success or response.error:
        return response.model_copy(update={"data": None})

    # Gateway results use {username, displayName, videos}. Older clients may
    # also see the list directly or wrapped in the shared data envelope.
    rows = response.data
    if isinstance(rows, dict):
        owner = rows.get("username")
        if owner is not None and (
            not isinstance(owner, str)
            or owner.lstrip("@").casefold() != username.lstrip("@").casefold()
        ):
            raise ByCrawlError("Invalid TikTok video owner for this request")
        if _failed(rows):
            raise ByCrawlError("Invalid TikTok video list")
        rows = rows.get("videos")
    if not isinstance(rows, list) or len(rows) > (30 if count is None else count):
        raise ByCrawlError("Invalid TikTok video list")
    videos = [_video(row) for row in rows]
    if len({video.id for video in videos}) != len(videos):
        raise ByCrawlError("Invalid TikTok video list with duplicate IDs")
    return response.model_copy(update={"data": videos})


def _check_count(count: int | None) -> None:
    if count is not None and (type(count) is not int or not 1 <= count <= 50):
        raise ValueError("TikTok video count must be an integer from 1 to 50")


class TikTok(APIResource):
    """Sync TikTok namespace."""

    def get_video(self, video_id: str) -> APIResponse[TikTokVideo]:
        return _video_detail(self._get(f"/tiktok/videos/{video_id}"), video_id)

    def get_user(self, username: str) -> APIResponse[TikTokUser]:
        return self._get(f"/tiktok/users/{username}", cast_to=TikTokUser)

    def get_user_videos(
        self, username: str, *, count: int | None = None
    ) -> APIResponse[list[TikTokVideo]]:
        _check_count(count)
        response = self._get(f"/tiktok/users/{username}/videos", params={"count": count})
        return _user_videos(response, username, count)

    def get_video_comments(
        self, video_id: str, *, cursor: str | None = None
    ) -> APIResponse[dict[str, Any]]:
        return self._get(
            f"/tiktok/videos/{video_id}/comments", params={"cursor": cursor}
        )

    def search(
        self, q: str, *, count: int | None = None
    ) -> APIResponse[dict[str, Any]]:
        return self._get(
            "/tiktok/videos/search", params={"q": q, "count": count}
        )

    def get_video_subtitles(
        self, video_id: str, *, language: str = "en"
    ) -> APIResponse[dict[str, Any]]:
        return self._get(
            f"/tiktok/videos/{video_id}/subtitles", params={"language": language}
        )

    # -- Auto-pagination iterators --

    def iter_video_comments(self, video_id: str) -> Iterator[TikTokComment]:
        return self._paginate(
            f"/tiktok/videos/{video_id}/comments",
            params={},
            items_key="comments",
            cast_to=TikTokComment,
        )


class AsyncTikTok(AsyncAPIResource):
    """Async TikTok namespace."""

    async def get_video(self, video_id: str) -> APIResponse[TikTokVideo]:
        return _video_detail(await self._get(f"/tiktok/videos/{video_id}"), video_id)

    async def get_user(self, username: str) -> APIResponse[TikTokUser]:
        return await self._get(f"/tiktok/users/{username}", cast_to=TikTokUser)

    async def get_user_videos(
        self, username: str, *, count: int | None = None
    ) -> APIResponse[list[TikTokVideo]]:
        _check_count(count)
        response = await self._get(f"/tiktok/users/{username}/videos", params={"count": count})
        return _user_videos(response, username, count)

    async def get_video_comments(
        self, video_id: str, *, cursor: str | None = None
    ) -> APIResponse[dict[str, Any]]:
        return await self._get(
            f"/tiktok/videos/{video_id}/comments", params={"cursor": cursor}
        )

    async def search(
        self, q: str, *, count: int | None = None
    ) -> APIResponse[dict[str, Any]]:
        return await self._get(
            "/tiktok/videos/search", params={"q": q, "count": count}
        )

    async def get_video_subtitles(
        self, video_id: str, *, language: str = "en"
    ) -> APIResponse[dict[str, Any]]:
        return await self._get(
            f"/tiktok/videos/{video_id}/subtitles", params={"language": language}
        )

    # -- Auto-pagination iterators --

    async def iter_video_comments(
        self, video_id: str
    ) -> AsyncIterator[TikTokComment]:
        async for item in self._paginate(
            f"/tiktok/videos/{video_id}/comments",
            params={},
            items_key="comments",
            cast_to=TikTokComment,
        ):
            yield item
