"""Read one website through its RSS/Atom feed with the real feed reader, and print the posts and stats.

No memory, no Supabase: nothing is remembered or published, so it can be run any number of times.
A site without a feed is read through its listing page, which calls the small model (SMALL_MODEL, OpenAI key from .env).

Usage:  uv run python scripts/try_feed.py https://example.org [more sites ...]
"""

import json
import sys

from harcerz_zwiadowca import platforms
from harcerz_zwiadowca.feeds import read_feed_account


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for link in sys.argv[1:]:
        try:
            site = platforms.account_url("web", link)
        except ValueError as e:
            print(f"\n=== {link}\n{e}")
            continue
        print(f"\n=== {site}")
        try:
            result = read_feed_account(site, None, "web")
        except Exception as e:  # noqa: BLE001 - report and go on with the next site
            print(f"Error: {type(e).__name__}: {e}")
            continue
        print(json.dumps(result.stats, indent=2, ensure_ascii=False))
        if result.page.blocked:
            print(f"Blocked: {result.page.blocked_reason}")
        for post in result.page.posts:
            first, _, rest = post.text.partition("\n\n")
            print(f"\n  {post.posted_at or '?':<16} {post.url}\n  {first}\n  {rest[:200].replace(chr(10), ' ')}")


if __name__ == "__main__":
    main()
