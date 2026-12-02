"""Read one account, sending only posts never seen before to the model, and remember them.

Run it twice on the same account: the second run should skip the known posts and make no model call.

Usage:  uv run python scripts/try_memory.py https://www.facebook.com/<page>
"""

import json
import sys

from harcerz_zwiadowca import config
from harcerz_zwiadowca.memory import Memory
from harcerz_zwiadowca.reader import read_account


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    url = sys.argv[1]

    with Memory(config.HARCERZ_MEMORY_DB) as mem:
        account_id, _ = mem.add_account("facebook", url, source="manual")

        result = read_account(url, memory=mem)
        if result.page.blocked:
            mem.mark_checked(account_id, ok=False)
            sys.exit(f"Blocked: {result.page.blocked_reason}")

        # second line of defence: catches the same text under a different link
        new_items = mem.filter_unseen(result.page.posts, platform="facebook", author=url)
        mem.remember_items(new_items)
        mem.mark_checked(account_id, ok=True)

        print(json.dumps(result.stats, indent=2))
        print(f"\n{len(new_items)} new posts remembered, {mem.seen_count()} in memory in total")
        for it in new_items:
            print(f"  NEW  {it['posted_at'] or '?':<16} {it['item_key']}")


if __name__ == "__main__":
    main()
