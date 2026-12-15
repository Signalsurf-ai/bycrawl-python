"""Threads platform namespace."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

from .._exceptions import ByCrawlError
from .._http import ResponseWrapper
from .._resource import APIResource, AsyncAPIResource, _parse_credit, _parse_rate_limit
from .._types import (
    APIResponse,
    ThreadsPost,
    ThreadsSearchInfo,
    ThreadsSearchResponse,
    ThreadsUser,
)


def _search_count(
    q: str, count: int | str | None, search_type: str | None, cursor: str | None
) -> int | None:
    """Validate before a metered read, including numeric values from CLI options."""
    if not isinstance(q, str) or not q.strip():
        raise ValueError("Threads post search requires a keyword")
    if search_type not in (None, "top", "recent"):
        raise ValueError("Threads search_type must be top or recent")
    if cursor is not None:
        raise ValueError("Threads post search does not support cursor pagination")
    if count is None:
        return None
    if isinstance(count, str) and count.isascii() and count.isdecimal() and len(count) <= 10:
        count = int(count)
    limit = 200 if search_type == "recent" else 25
    if type(count) is not int or not 1 <= count <= limit:
        raise ValueError(f"Threads post count must be an integer from 1 to {limit}")
    return count


def _flag(value: object) -> bool:
    if type(value) in (bool, int, str):
        if value in (True, "true", "1"):
            return True
        if value in (False, "false", "0"):
            return False
    raise ByCrawlError("Invalid Threads status flag")


def _state(raw: dict[str, Any]) -> tuple[bool, bool]:
    flags = {_flag(raw[key]) for key in ("success", "ok") if key in raw}
    error = raw.get("error")
    if error is not None and not isinstance(error, str):
        raise ByCrawlError("Invalid Threads error field")
    if raw.get("warning") or raw.get("errors"):
        raise ByCrawlError("Invalid Threads result status")
    for key in ("status_code", "statusCode"):
        code = raw.get(key, 200)
        if type(code) not in (str, int) or str(code) not in ("0", "200"):
            raise ByCrawlError("Invalid Threads status code")
    queued = _flag(raw.get("queued", False))
    if len(flags) > 1 or (error and True in flags) or (queued and (error or False in flags)):
        raise ByCrawlError("Inconsistent Threads result status")
    return not (error or False in flags), queued


def _search_response(wrapper: ResponseWrapper, count: int | None) -> ThreadsSearchResponse:
    """Preserve the sibling search object while keeping .data as a list of posts."""
    raw = wrapper.data
    outer = raw if isinstance(raw, dict) else {}
    success, queued = _state(outer)
    try:
        result = ThreadsSearchResponse(
            success=success,
            queued=queued,
            error=outer.get("error"),
            credit=_parse_credit(wrapper.headers),
            rate_limit=_parse_rate_limit(wrapper.headers),
        )
        if not success or queued:
            return result

        page = outer.get("data", raw)
        if "data" in outer and "posts" in outer:
            raise ByCrawlError("Ambiguous Threads search page")
        if isinstance(page, dict):
            if page is not raw and _state(page) != (True, False):
                raise ByCrawlError("Invalid nested Threads search status")
            rows = page.get("posts")
        else:
            rows = page
        expected = count if count is not None else 10
        if not isinstance(rows, list) or len(rows) > expected:
            raise ByCrawlError("Invalid Threads search page")

        summary = outer.get("search")
        if isinstance(page, dict) and page is not raw and "search" in page:
            if "search" in outer:
                raise ByCrawlError("Ambiguous Threads search summary")
            summary = page["search"]
        if summary is not None:
            info = ThreadsSearchInfo.model_validate(summary)
            if (
                info.requested_count != expected
                or info.returned_count != len(rows)
                or info.partial != (info.reason is not None)
            ):
                raise ByCrawlError("Inconsistent Threads search summary")
            result.search = info

        posts = []
        for row in rows:
            if not isinstance(row, dict) or _state(row) != (True, False):
                raise ByCrawlError("Invalid Threads search entry")
            post = ThreadsPost.model_validate(row)
            if not post.id or post.id.strip() != post.id:
                raise ByCrawlError("Invalid Threads post ID")
            posts.append(post)
        result.data = posts
        return result
    except (TypeError, ValueError, OverflowError):
        # Validation errors can include post contents or a raw header.
        raise ByCrawlError("Invalid Threads search response") from None


class Threads(APIResource):
    """Sync Threads namespace."""

    def get_post(self, post_id: str) -> APIResponse[ThreadsPost]:
        return self._get(f"/threads/posts/{post_id}", cast_to=ThreadsPost)

    def get_posts(
        self, ids: list[str]
    ) -> APIResponse[list[ThreadsPost]]:
        return self._get(
            "/threads/posts",
            params={"ids": ",".join(ids)},
            cast_to=ThreadsPost,
        )

    def search_posts(
        self,
        q: str,
        *,
        count: int | str | None = None,
        search_type: str | None = None,
        cursor: str | None = None,
    ) -> ThreadsSearchResponse:
        count = _search_count(q, count, search_type, cursor)
        raw = self._transport.request(
            "GET",
            "/threads/posts/search",
            params={"q": q, "count": count, "search_type": search_type},
        )
        return _search_response(raw, count)

    def get_post_replies(self, post_id: str) -> APIResponse[dict[str, Any]]:
        """Get direct replies to a Threads post.

        Returns ``{rootPost, replies, totalReplies, hasMore}``. Anonymous SSR
        embeds ~20 top-level replies per post; pagination is not supported.
        """
        return self._get(f"/threads/posts/{post_id}/replies")

    def get_user(self, username: str) -> APIResponse[ThreadsUser]:
        return self._get(f"/threads/users/{username}", cast_to=ThreadsUser)

    def get_user_posts(
        self,
        user_id: str,
        *,
        cursor: str | None = None,
        count: int | None = None,
    ) -> APIResponse[dict[str, Any]]:
        return self._get(
            f"/threads/users/{user_id}/posts",
            params={"cursor": cursor, "count": count},
        )

    def get_user_replies(
        self,
        user_id: str,
        *,
        cursor: str | None = None,
        count: int | None = None,
    ) -> APIResponse[dict[str, Any]]:
        return self._get(
            f"/threads/users/{user_id}/replies",
            params={"cursor": cursor, "count": count},
        )

    def search_users(
        self, q: str, *, count: int | None = None
    ) -> APIResponse[list[ThreadsUser]]:
        return self._get_list(
            "/threads/users/search",
            params={"q": q, "count": count},
            items_key="users",
            cast_to=ThreadsUser,
        )

    def get_public_feed(
        self,
        *,
        cursor: str | None = None,
        count: int | None = None,
        country: str | None = None,
    ) -> APIResponse[dict[str, Any]]:
        return self._get(
            "/threads/feed/public",
            params={"cursor": cursor, "count": count, "country": country},
        )

    # -- Auto-pagination iterators --

    def iter_user_posts(
        self, user_id: str, *, count: int | None = None
    ) -> Iterator[ThreadsPost]:
        return self._paginate(
            f"/threads/users/{user_id}/posts",
            params={"count": count},
            items_key="posts",
            cast_to=ThreadsPost,
        )

    def iter_user_replies(
        self, user_id: str, *, count: int | None = None
    ) -> Iterator[ThreadsPost]:
        return self._paginate(
            f"/threads/users/{user_id}/replies",
            params={"count": count},
            items_key="replies",
            cast_to=ThreadsPost,
        )


class AsyncThreads(AsyncAPIResource):
    """Async Threads namespace."""

    async def get_post(
        self, post_id: str
    ) -> APIResponse[ThreadsPost]:
        return await self._get(
            f"/threads/posts/{post_id}", cast_to=ThreadsPost
        )

    async def get_posts(
        self, ids: list[str]
    ) -> APIResponse[list[ThreadsPost]]:
        return await self._get(
            "/threads/posts",
            params={"ids": ",".join(ids)},
            cast_to=ThreadsPost,
        )

    async def search_posts(
        self,
        q: str,
        *,
        count: int | str | None = None,
        search_type: str | None = None,
        cursor: str | None = None,
    ) -> ThreadsSearchResponse:
        count = _search_count(q, count, search_type, cursor)
        raw = await self._transport.request(
            "GET",
            "/threads/posts/search",
            params={"q": q, "count": count, "search_type": search_type},
        )
        return _search_response(raw, count)

    async def get_post_replies(self, post_id: str) -> APIResponse[dict[str, Any]]:
        """Get direct replies to a Threads post.

        Returns ``{rootPost, replies, totalReplies, hasMore}``. Anonymous SSR
        embeds ~20 top-level replies per post; pagination is not supported.
        """
        return await self._get(f"/threads/posts/{post_id}/replies")

    async def get_user(self, username: str) -> APIResponse[ThreadsUser]:
        return await self._get(f"/threads/users/{username}", cast_to=ThreadsUser)

    async def get_user_posts(
        self,
        user_id: str,
        *,
        cursor: str | None = None,
        count: int | None = None,
    ) -> APIResponse[dict[str, Any]]:
        return await self._get(
            f"/threads/users/{user_id}/posts",
            params={"cursor": cursor, "count": count},
        )

    async def get_user_replies(
        self,
        user_id: str,
        *,
        cursor: str | None = None,
        count: int | None = None,
    ) -> APIResponse[dict[str, Any]]:
        return await self._get(
            f"/threads/users/{user_id}/replies",
            params={"cursor": cursor, "count": count},
        )

    async def search_users(
        self, q: str, *, count: int | None = None
    ) -> APIResponse[list[ThreadsUser]]:
        return await self._get_list(
            "/threads/users/search",
            params={"q": q, "count": count},
            items_key="users",
            cast_to=ThreadsUser,
        )

    async def get_public_feed(
        self,
        *,
        cursor: str | None = None,
        count: int | None = None,
        country: str | None = None,
    ) -> APIResponse[dict[str, Any]]:
        return await self._get(
            "/threads/feed/public",
            params={"cursor": cursor, "count": count, "country": country},
        )

    # -- Auto-pagination iterators --

    async def iter_user_posts(
        self, user_id: str, *, count: int | None = None
    ) -> AsyncIterator[ThreadsPost]:
        async for item in self._paginate(
            f"/threads/users/{user_id}/posts",
            params={"count": count},
            items_key="posts",
            cast_to=ThreadsPost,
        ):
            yield item

    async def iter_user_replies(
        self, user_id: str, *, count: int | None = None
    ) -> AsyncIterator[ThreadsPost]:
        async for item in self._paginate(
            f"/threads/users/{user_id}/replies",
            params={"count": count},
            items_key="replies",
            cast_to=ThreadsPost,
        ):
            yield item
