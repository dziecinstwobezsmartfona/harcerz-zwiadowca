"""Run saved research searches (PubMed / OpenAlex URLs) with the real research reader, and print the papers and stats.

No memory, no model, no Supabase: nothing is remembered or published, so it can be run any number of times.
OpenAlex searches need OPENALEX_API_KEY in .env.

Usage:  uv run python scripts/try_research.py "https://pubmed.ncbi.nlm.nih.gov/?term=..." ["https://openalex.org/works?..." ...]
"""

import json
import sys

from harcerz_zwiadowca import platforms
from harcerz_zwiadowca.research import read_research_account


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for link in sys.argv[1:]:
        try:
            search = platforms.account_url("research", link)
        except ValueError as e:
            print(f"\n=== {link}\n{e}")
            continue
        print(f"\n=== {search}")
        try:
            result = read_research_account(search, None, "research")
        except Exception as e:  # noqa: BLE001 - report and go on with the next search
            print(f"Error: {type(e).__name__}: {e}")
            continue
        print(json.dumps(result.stats, indent=2, ensure_ascii=False))
        for post in result.page.posts:
            title, _, rest = post.text.partition("\n\n")
            meta, _, abstract = rest.partition("\n\n")
            print(f"\n  {post.url}\n  {title}\n  {meta}\n  {abstract[:200].replace(chr(10), ' ')}")


if __name__ == "__main__":
    main()
