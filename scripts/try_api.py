"""Check the API store SQL (api_store.py and the new writes in accounts.py) end to end, then delete the test rows.

    uv run python scripts/try_api.py [--keep] [--store-url URL]
    uv run python scripts/try_api.py --seed-only     # only the test rows, e.g. to curl a local `uv run harcerz-api`
    uv run python scripts/try_api.py --cleanup       # only delete the test rows

Set-up (with SUPABASE_DB_URL, the owner): a test account and a test digest dated 2000-01-01 with three items.
The test account is 'paused', so a scheduled agent run never tries to read it.
Then, through PostgresApiStore: summary -> digests list and detail -> items filters and pagination -> verdicts
(set, idempotent, back to pending, missing ids, reviewed_since) -> accounts with stats -> manual edits, blocked
while a proposal is pending -> proposals list, detail and decision -> manual add.

--store-url runs the store with another connection string, e.g. the restricted harcerz_api role
(sql/api_role.sql). Then it also checks that the role can't delete accounts or insert digest items.
Set-up and clean-up always use SUPABASE_DB_URL.
"""

import argparse
from datetime import UTC, date, datetime, timedelta

import psycopg

from harcerz_socjalny import config
from harcerz_socjalny.accounts import PendingProposalError
from harcerz_socjalny.api_store import PostgresApiStore, group_items_by_story
from harcerz_socjalny.publish import SupabasePublisher

TEST_DATE = date(2000, 1, 1)
PREFIX = "https://facebook.com/harcerz-socjalny-test-api"
ACCOUNT = PREFIX + "-account"
POSTS = [f"https://facebook.com/harcerz-socjalny-test-api-account/posts/{n}" for n in (1, 2, 3)]


def publication() -> dict:
    return {
        "digest_date": TEST_DATE.isoformat(),
        "headline": "Test API (scripts/try_api.py)",
        "summary": "zażółć gęślą jaźń",
        "stories": [{"title": "Historia A", "summary": "A", "urls": POSTS[:2]},
                    {"title": "Historia B", "summary": "B", "urls": POSTS[2:]}],
        "ideas": [{"title": "Pomysł", "format": "post", "angle": "Test"}],
        "items": [
            {"platform": "facebook", "account_url": ACCOUNT, "author": "Test", "url": url, "posted_at": "2000-01-01T08:00:00",
             "excerpt": f"Fragment {n}", "category": "research", "relevance": rel, "story_title": story}
            for n, (url, rel, story) in enumerate(zip(POSTS, (9, 10, 8), ("Historia A", "Historia A", "Historia B"), strict=True))
        ],
        "stats": {"test": True},
        "langsmith_trace_url": None,
        "account_checks": [{"platform": "facebook", "account_url": ACCOUNT, "checked_at": f"{day}T08:00:00+00:00",
                            "status": status, "new_posts": 1, "relevant_posts": 1, "digest_items": 1}
                           for day, status in ((date.today() - timedelta(days=2), "ok"), (date.today() - timedelta(days=1), "blocked"))],
    }


def cleanup(conn) -> None:
    conn.execute("DELETE FROM digests WHERE digest_date = %s", (TEST_DATE,))
    conn.execute("DELETE FROM accounts WHERE url LIKE %s", (PREFIX + "%",))  # checks and proposals go with them


def seed(conn) -> tuple[int, int, list[int]]:
    """Fresh test rows (old ones deleted first): returns (account id, digest id, item ids)."""
    cleanup(conn)
    account_id = conn.execute(
        "INSERT INTO accounts (platform, url, name, status, source) VALUES ('facebook', %s, 'Test API', 'paused', 'manual') RETURNING id",
        (ACCOUNT,),
    ).fetchone()[0]
    SupabasePublisher(config.SUPABASE_DB_URL)(publication())
    digest_id = conn.execute("SELECT id FROM digests WHERE digest_date = %s", (TEST_DATE,)).fetchone()[0]
    item_ids = [r[0] for r in conn.execute("SELECT id FROM digest_items WHERE digest_id = %s ORDER BY id", (digest_id,))]
    return account_id, digest_id, item_ids


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="leave the test rows in Supabase")
    parser.add_argument("--store-url", help="connection string for the store (default: SUPABASE_DB_URL)")
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--seed-only", action="store_true", help="create the test rows and exit (no checks, no clean-up)")
    only.add_argument("--cleanup", action="store_true", help="only delete the test rows")
    args = parser.parse_args()

    store = PostgresApiStore(args.store_url or config.SUPABASE_DB_URL)
    with psycopg.connect(config.SUPABASE_DB_URL, autocommit=True) as owner:
        if args.cleanup:
            cleanup(owner)
            print("test rows deleted")
            return
        account_id, digest_id, item_ids = seed(owner)
        print(f"0. set-up: account {account_id} (paused), digest {digest_id} ({TEST_DATE}), items {item_ids}")
        if args.seed_only:
            print("left in Supabase; delete with --cleanup")
            return
        try:
            check(store, PostgresApiStore(config.SUPABASE_DB_URL), account_id, args.store_url)
        finally:
            if not args.keep:
                cleanup(owner)
                print("test rows deleted")
    print("OK")


def check(store: PostgresApiStore, owner: PostgresApiStore, account_id: int, restricted: str | None) -> None:
    """`store` is what the API would use; `owner` only writes what the agent writes (a proposal)."""
    summary = store.summary(window_days=100_000)  # window wide enough to include 2000-01-01
    print("1. summary:", summary["pending_items"], "pending items,", summary["pending_proposals"])
    assert summary["pending_items"] >= 3 and summary["latest_digest"] is not None

    page = store.list_digests(limit=1, before=TEST_DATE + timedelta(days=1))
    d = page.rows[0]
    print("2. digest:", d["id"], d["digest_date"], (d["pending"], d["selected"], d["rejected"]))
    assert d["digest_date"] == TEST_DATE and (d["pending"], d["selected"], d["rejected"]) == (3, 0, 0)

    digest = store.get_digest(digest_id=d["id"])
    assert digest == store.get_digest(digest_date=TEST_DATE) and len(digest["items"]) == 3
    groups = group_items_by_story(digest["stories"], digest["items"])
    print("3. stories:", [(g["title"], [it["relevance"] for it in g["items"]]) for g in groups])
    assert [(g["title"], len(g["items"])) for g in groups] == [("Historia A", 2), ("Historia B", 1)]
    assert all(it["account_id"] == account_id and it["account_name"] == "Test API" for it in digest["items"])
    assert store.get_digest(digest_id=-1) is None

    first = store.list_items(digest_id=d["id"], limit=2)
    rest = store.list_items(digest_id=d["id"], limit=2, after=first.next_key)
    ids = [it["id"] for it in first.rows + rest.rows]
    print("4. items pages:", [it["id"] for it in first.rows], [it["id"] for it in rest.rows])
    assert first.next_key is not None and rest.next_key is None and ids == sorted(ids, reverse=True) and len(ids) == 3
    assert len(store.list_items(digest_id=d["id"], min_relevance=9).rows) == 2
    assert len(store.list_items(account_id=account_id, category="research", since=TEST_DATE, until=TEST_DATE).rows) == 3

    before = datetime.now(UTC) - timedelta(minutes=5)
    a, b, c = sorted(ids)
    assert store.set_review_status([a, b, -1], "selected") == [a, b]
    reviewed_at = {it["id"]: it["reviewed_at"] for it in store.get_items([a, b])}
    assert all(reviewed_at.values())
    assert store.set_review_status([a], "selected") == [a]
    assert store.get_items([a])[0]["reviewed_at"] == reviewed_at[a], "the same verdict again keeps reviewed_at"
    store.set_review_status([c], "rejected")
    polled = store.list_items(review_status="selected", reviewed_since=before, digest_id=d["id"], limit=1)
    polled2 = store.list_items(review_status="selected", reviewed_since=before, digest_id=d["id"], limit=1, after=polled.next_key)
    print("5. verdicts: selected", [a, b], "rejected", [c], "| polled", polled.rows[0]["id"], polled2.rows[0]["id"])
    assert {polled.rows[0]["id"], polled2.rows[0]["id"]} == {a, b}
    store.set_review_status([b], "pending")
    assert store.get_items([b])[0]["reviewed_at"] is None, "back to pending clears reviewed_at"

    accounts = store.find_accounts(source="manual", limit=200)
    while not any(acc["id"] == account_id for acc in accounts.rows) and accounts.next_key:
        accounts = store.find_accounts(source="manual", limit=200, after=accounts.next_key)
    acc = next(x for x in accounts.rows if x["id"] == account_id)
    print("6. account stats:", acc["performance"], acc["at_risk_reason"])
    assert acc["performance"]["checks"] == 2 and acc["performance"]["ok_rate"] == 0.5
    # verdicts count by digest date: the 2000-01-01 test digest is outside the review window
    assert (acc["performance"]["selected"], acc["performance"]["rejected"]) == (0, 0)
    detail = store.get_account(account_id)
    assert len(detail["checks"]) == 2 and len(detail["items"]) == 3 and detail["proposals"] == []
    assert store.get_account(-1) is None

    edited = store.update_account(account_id, name="Test API 2", note="notatka", status="paused")
    assert (edited["name"], edited["note"], edited["status"]) == ("Test API 2", "notatka", "paused")
    assert store.update_account(account_id, note="")["note"] is None
    assert store.update_account(-1, status="active") is None
    owner.save_review([{"account_id": account_id, "reason": "inactive", "evidence": {"test": True}}], [], [])
    try:
        store.update_account(account_id, status="active")
        raise AssertionError("a status change must wait for the pending proposal")
    except PendingProposalError as e:
        print("7. manual edits ok; blocked by", e)
    assert store.update_account(account_id, name="Test API")["name"] == "Test API", "name edits are still allowed"

    proposals = store.find_proposals(kind="remove", limit=200)
    prop = next(p for p in proposals.rows if p["account_id"] == account_id)
    assert store.get_proposal(prop["id"]) == prop and prop["account_url"] == ACCOUNT
    assert store.pending_proposals_for([account_id]) == {account_id: {"id": prop["id"], "kind": "remove"}}
    decided = store.decide(prop["id"], accept=False)
    print("8. proposal", prop["id"], decided["status"], "| account status:", decided["account_status"] or "unchanged")
    assert decided["status"] == "dismissed" and store.decide(prop["id"], accept=True) is None
    assert store.update_account(account_id, status="active")["status"] == "active"

    new_id, is_new = store.add_account("facebook", PREFIX + "-added/", name="Dodane", status="active", source="manual")
    assert is_new and store.add_account("facebook", PREFIX + "-added") == (new_id, False)
    print("9. manual add:", new_id)

    if restricted:
        for label, sql in (("delete an account", "DELETE FROM accounts WHERE id = %s"),
                           ("insert a digest item", "INSERT INTO digest_items (digest_id, platform, url) VALUES (%s, 'x', 'x')")):
            try:
                with store._cursor() as cur:
                    cur.execute(sql, (d["id"] if "digest" in label else account_id,))
                    if cur.rowcount > 0:
                        raise AssertionError(f"the API role could {label}")
            except psycopg.errors.InsufficientPrivilege:
                pass
            print(f"10. API role can't {label}")


if __name__ == "__main__":
    main()
