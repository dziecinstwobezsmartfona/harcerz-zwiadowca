"""Check the Supabase publish SQL end to end on a test date, then delete the test rows.

    uv run python scripts/try_publish.py [--keep]

Steps: insert a digest with news -> a "no news" digest must keep it -> a new digest with news replaces it,
but an item a reader selected survives. Every publish also stores an account check for a test account,
and digest items are linked to it.
"""

import argparse

import psycopg

from harcerz_socjalny import config
from harcerz_socjalny.publish import SupabasePublisher

TEST_DATE = "2000-01-01"
TEST_ACCOUNT = "https://facebook.com/harcerz-socjalny-test-account"


def digest(headline: str, urls: list[str], checked_at: str) -> dict:
    return {
        "digest_date": TEST_DATE,
        "headline": headline,
        "summary": "Test publikacji (scripts/try_publish.py) — zażółć gęślą jaźń",
        "stories": [{"title": "Historia testowa", "summary": "Opis", "urls": urls}] if urls else [],
        "ideas": [],
        "items": [
            {"platform": "facebook", "account_url": TEST_ACCOUNT, "author": "Test", "url": u, "posted_at": "2000-01-01T08:00:00",
             "excerpt": "Fragment", "category": "research", "relevance": 9, "story_title": "Historia testowa"}
            for u in urls
        ],
        "stats": {"test": True},
        "langsmith_trace_url": None,
        "account_checks": [{"platform": "facebook", "account_url": TEST_ACCOUNT, "checked_at": checked_at,
                            "status": "ok", "new_posts": len(urls), "relevant_posts": len(urls),
                            "digest_items": len(urls)}],
    }


def show(conn) -> tuple:
    row = conn.execute(
        "SELECT d.headline, count(i.id) FROM digests d LEFT JOIN digest_items i ON i.digest_id = d.id "
        "WHERE d.digest_date = %s GROUP BY d.id",
        (TEST_DATE,),
    ).fetchone()
    print("   in Supabase:", row)
    return row


def checks(conn) -> int:
    return conn.execute(
        "SELECT count(*) FROM account_checks c JOIN accounts a ON a.id = c.account_id WHERE a.url = %s", (TEST_ACCOUNT,)
    ).fetchone()[0]


def cleanup(conn) -> None:
    conn.execute("DELETE FROM digests WHERE digest_date = %s", (TEST_DATE,))
    conn.execute("DELETE FROM accounts WHERE url = %s", (TEST_ACCOUNT,))  # its checks go with it


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="leave the test rows in Supabase")
    args = parser.parse_args()

    publish = SupabasePublisher(config.SUPABASE_DB_URL)
    with psycopg.connect(config.SUPABASE_DB_URL, autocommit=True) as conn:
        cleanup(conn)
        conn.execute("INSERT INTO accounts (platform, url, name, status) VALUES ('facebook', %s, 'Test', 'paused')",
                     (TEST_ACCOUNT,))

        first = digest("Pierwszy", ["https://example.com/1", "https://example.com/2"], "2000-01-01T08:00:00+00:00")
        print("1. digest with news:", publish(first))
        assert show(conn) == ("Pierwszy", 2)
        linked = conn.execute(
            "SELECT count(*) FROM digest_items i JOIN accounts a ON a.id = i.account_id WHERE a.url = %s",
            (TEST_ACCOUNT,)).fetchone()[0]
        assert linked == 2, "digest items must be linked to their account"
        print("   publishing the same digest again (outbox resend) adds no check:", publish(first))
        assert checks(conn) == 1

        print("2. no-news digest:", publish(digest("Brak nowości", [], "2000-01-01T09:00:00+00:00")))
        assert show(conn) == ("Pierwszy", 2), "a no-news digest must not replace an existing one"
        assert checks(conn) == 2, "the check is stored even when the digest is kept"

        conn.execute("UPDATE digest_items SET review_status = 'selected', reviewed_at = now() WHERE url = %s",
                     ("https://example.com/1",))
        print("3. new digest with news:", publish(digest("Drugi", ["https://example.com/3"], "2000-01-01T10:00:00+00:00")))
        assert show(conn) == ("Drugi", 2), "the selected item stays next to the new one"
        assert checks(conn) == 3

        if not args.keep:
            cleanup(conn)
            print("test rows deleted")
    print("OK")


if __name__ == "__main__":
    main()
