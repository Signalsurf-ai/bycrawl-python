# ByCrawl Python SDK

The official Python SDK for the [ByCrawl](https://bycrawl.com) social media data API.

Supports **Threads, Facebook, X (Twitter), Instagram, Reddit, LinkedIn, TikTok, YouTube, Google Maps, and 104**.

## Installation

```bash
pip install bycrawl
```

## Quick Start

```python
from bycrawl import ByCrawl

# Set BYCRAWL_API_KEY in your environment first.
client = ByCrawl(max_retries=0)
# One successful first batch costs 2 credits. Use a username.
page = client.threads.get_user_posts("zuck")
if page.success and not page.queued and page.data is not None:
    print(len(page.data["posts"]))
```

## Platform Examples

### Threads

This example targets the updated source. The 0.6.0 wheel can reject posts
with an author username but no author ID, or with unknown engagement counts.
That wheel can also reject a profile with a null ID.
For that wheel, use the [HTTP examples](https://www.bycrawl.com/en/docs/api-reference/threads)
to work with post details, batches or search metadata. A parsing error can
follow a billable success. Check Usage before repeating a request.

```python
# One successful search costs 3 credits, including an empty response.
result = client.threads.search_posts("coffee", count=5, search_type="recent")
if result.queued or not result.success or result.data is None:
    print("No completed search")
else:
    if result.search is None:
        print("Coverage unknown")
    elif result.search.partial:
        print("Incomplete response", result.search.returned_count)
    for post in result.data:
        likes = post.stats.likes if post.stats is not None else None
        print(post.canonical_id, post.dedup_key, likes)
```

Both clients keep the list in `result.data`. A partial result can be empty.
A response with `partial=False` still cannot establish that every public post
was found. Save available rows and keep the search status with the batch.
Use a nonempty `dedup_key` to match a post across batches. Preserve rows
without a key separately. Missing or null engagement counts are `None`.
A measured zero stays zero. Post authors may have only a username, while a
standalone profile includes an ID field that can be null.

Use 1 to 25 results for `top` and 1 to 200 for `recent`. Both clients
accept a count as an integer or a short string of decimal digits. An invalid
count, blank keyword, invalid sort or cursor fails before the network call.

### X (Twitter)

```python
user = client.x.get_user("elonmusk")
tweet = client.x.get_post("1234567890")

# Auto-paginate all posts
for post in client.x.iter_user_posts("elonmusk"):
    print(post.text)
```

### Instagram

```python
user = client.instagram.get_user("instagram")
print(user.data.follower_count)
```

### TikTok

```python
# This example makes one real request. A successful list costs 2 credits.
result = client.tiktok.get_user_videos("khaby.lame", count=2)
if result.queued:
    print("Request pending")
elif not result.success or result.data is None:
    print("Request failed")
elif not result.data:
    print("No videos returned")
else:
    for clip in result.data:
        print(clip.id, clip.duration)
```

This example uses the updated source. The 0.6.0 release may parse the list
incorrectly. A completed profile video request returns a list of `TikTokVideo` objects in
`result.data`, including an empty list when the profile has no returned videos.
Pass a count from 1 to 50 (default 30). For a single clip use
`client.tiktok.get_video(video_id)`. The public Gateway returns text for
`author` and `music`. The SDK also accepts older object forms and missing fields.
The async client exposes the same results with `await`.

### Reddit

```python
sub = client.reddit.get_subreddit("python")
posts = client.reddit.get_subreddit_posts("python", sort="hot")
```

### LinkedIn

```python
company = client.linkedin.get_company("google")
jobs = client.linkedin.search_jobs(q="software engineer", location="Taiwan")

# Auto-paginate jobs
for job in client.linkedin.iter_search_jobs(q="data scientist"):
    print(job.title, job.location)
```

### YouTube

```python
video = client.youtube.get_video("dQw4w9WgXcQ")
channel = client.youtube.get_channel("@mkbhd")
results = client.youtube.search("machine learning", count=5)
transcript = client.youtube.get_video_transcription("dQw4w9WgXcQ", language="en")
```

### Google Maps

```python
results = client.gmaps.search("coffee shops in Tokyo", language="en")
place = client.gmaps.get_place("Blue Bottle Coffee Tokyo")
```

### Facebook

```python
page = client.facebook.get_user("NASA")
posts = client.facebook.get_user_posts("NASA")
```

### 104 Jobs

```python
jobs = client.job104.search_jobs(q="Python工程師")
job = client.job104.get_job("job_id")
```

## Async Support

```python
import asyncio
from bycrawl import AsyncByCrawl

async def main():
    async with AsyncByCrawl(api_key="sk_byc_...") as client:
        post = await client.threads.get_post("DQt-ox3kdE4")
        print(post.data.text)

asyncio.run(main())
```

## Rate Limit & Credit Info

Inspect rate limits and credit usage when the API returns these headers.

```python
resp = client.threads.get_post("DQt-ox3kdE4")
if resp.rate_limit:
    print(resp.rate_limit.remaining)
if resp.credit:
    print(resp.credit.remaining)
```

## Error Handling

```python
from bycrawl import APIError, NotFoundError, RateLimitError

try:
    client.threads.get_post("invalid")
except NotFoundError:
    print("Post not found")
except RateLimitError as e:
    if e.refund_unconfirmed:
        print("Check the request in Usage before trying again.")
    elif e.reason == "account":
        print("Check the account balance in Billing.")
    elif e.reason == "key":
        print("Check this key's allowance.")
    elif e.retry_after is not None:
        print(f"Wait at least {e.retry_after:g} seconds.")
    else:
        print("Check the limit and Usage before retrying.")
except APIError as e:
    if e.refund_unconfirmed:
        print("Verify the refund in Usage.")
    raise
```

### Repeated requests

These rules apply to the updated source. The published 0.6.0 client can retry
credit denials and read timeouts. Set `max_retries=0` on that version to
control retries yourself.

Both clients allow two additional attempts by default. Only GET and HEAD
can retry automatically, after a connection failure, temporary throttling, or
an eligible 500, 502, 503 or 504. A valid `Retry-After` in seconds or HTTP date
format is a lower bound. A malformed value or a wait over eight seconds
returns the error immediately. Check `retry_after` before scheduling another
attempt. The SDK does not retry a 429 with an unknown cause and no wait hint.

Account and key limits need action before another request. The SDK stops on
credit cost, receipt or refund headers and after read or write timeouts. A
timeout can happen after the server accepted the call. Check Usage before
trying again. Cursor iterators raise `ByCrawlError` on a missing continuation
or repeated token so they cannot keep requesting the same page.

## Environment Variable

You can set your API key as an environment variable instead of passing it directly:

```bash
export BYCRAWL_API_KEY="sk_byc_..."
```

```python
client = ByCrawl()  # picks up from env
```

## Links

- [Website](https://bycrawl.com)
- [GitHub](https://github.com/Signalsurf-ai/bycrawl-python)
