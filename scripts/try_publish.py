"""Check the Supabase publish SQL end to end on a test date, then delete the test rows.

    uv run python scripts/try_publish.py [--keep]

Steps: insert a digest with news -> a "no news" digest must keep it -> a new digest with news replaces it.
"""

import argparse

import psycopg

from harcerz_socjalny import config
from harcerz_socjalny.publish import SupabasePublisher

TEST_DATE = "2000-01-01"


def digest(headline: str, urls: list[str]) -> dict:
    return {
        "digest_date": TEST_DATE,
        "headline": headline,
        "summary": "Test publikacji (scripts/try_publish.py) — zażółć gęślą jaźń",
        "stories": [{"title": "Historia testowa", "summary": "Opis", "urls": urls}] if urls else [],
        "ideas": [],
        "items": [
            {"platform": "facebook", "author": "Test", "url": u, "posted_at": "2000-01-01T08:00:00",
             "excerpt": "Fragment", "category": "research", "relevance": 9, "story_title": "Historia testowa"}
            for u in urls
        ],
        "stats": {"test": True},
        "langsmith_trace_url": None,
    }


def show(conn) -> tuple:
    row = conn.execute(
        "SELECT d.headline, count(i.id) FROM digests d LEFT JOIN digest_items i ON i.digest_id = d.id "
        "WHERE d.digest_date = %s GROUP BY d.id",
        (TEST_DATE,),
    ).fetchone()
    print("   in Supabase:", row)
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="leave the test rows in Supabase")
    args = parser.parse_args()

    publish = SupabasePublisher(config.SUPABASE_DB_URL)
    with psycopg.connect(config.SUPABASE_DB_URL, autocommit=True) as conn:
        conn.execute("DELETE FROM digests WHERE digest_date = %s", (TEST_DATE,))

        print("1. digest with news:", publish(digest("Pierwszy", ["https://example.com/1", "https://example.com/2"])))
        assert show(conn) == ("Pierwszy", 2)

        print("2. no-news digest:", publish(digest("Brak nowości", [])))
        assert show(conn) == ("Pierwszy", 2), "a no-news digest must not replace an existing one"

        print("3. new digest with news:", publish(digest("Drugi", ["https://example.com/3"])))
        assert show(conn) == ("Drugi", 1)

        if not args.keep:
            conn.execute("DELETE FROM digests WHERE digest_date = %s", (TEST_DATE,))
            print("test rows deleted")
    print("OK")


if __name__ == "__main__":
    main()
