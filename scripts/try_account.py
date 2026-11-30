"""Read one account and print what the agent extracted.

Usage:  uv run python scripts/try_account.py https://www.facebook.com/<page>
"""

import sys

from harcerz_socjalny.reader import read_account


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    page = read_account(sys.argv[1])
    print(page.model_dump_json(indent=2))
    if page.blocked:
        print(f"\nBlocked: {page.blocked_reason}", file=sys.stderr)
    else:
        missing = sum(1 for p in page.posts if not p.url)
        print(f"\n{len(page.posts)} posts, {missing} without a permalink", file=sys.stderr)


if __name__ == "__main__":
    main()
