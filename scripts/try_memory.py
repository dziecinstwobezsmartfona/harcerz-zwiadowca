"""Read one account, keep only posts never seen before, and remember them.

Run it twice on the same account: the first run should report new posts, the second run 0.

Usage:  uv run python scripts/try_memory.py https://www.facebook.com/<page>
"""

import sys

from harcerz_socjalny import config
from harcerz_socjalny.memory import Memory
from harcerz_socjalny.reader import read_account


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    url = sys.argv[1]

    with Memory(config.HARCERZ_MEMORY_DB) as mem:
        account_id, _ = mem.add_account("facebook", url, source="manual")

        page = read_account(url)
        if page.blocked:
            mem.mark_checked(account_id, ok=False)
            sys.exit(f"Blocked: {page.blocked_reason}")

        new_items = mem.filter_unseen(page.posts, platform="facebook", author=url)
        mem.remember_items(new_items)  # no relevance yet; the analysis step adds it later
        mem.mark_checked(account_id, ok=True)

        print(f"{len(page.posts)} posts read, {len(new_items)} new, {mem.seen_count()} remembered in total")
        for it in new_items:
            print(f"  NEW  {it['posted_at'] or '?':<16} {it['item_key']}")


if __name__ == "__main__":
    main()
