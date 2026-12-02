"""Read one account (without memory: every visible post goes to the model) and print what was extracted.

Usage:  uv run python scripts/try_account.py https://www.facebook.com/<page>
"""

import json
import sys

from harcerz_zwiadowca.reader import read_account


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    result = read_account(sys.argv[1])
    print(result.page.model_dump_json(indent=2))
    print(json.dumps(result.stats, indent=2), file=sys.stderr)
    if result.page.blocked:
        print(f"\nBlocked: {result.page.blocked_reason}", file=sys.stderr)


if __name__ == "__main__":
    main()
