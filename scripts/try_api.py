"""Check the API store SQL (api_store.py and the new writes in accounts.py) end to end, then delete the test rows.

    uv run python scripts/try_api.py [--keep] [--store-url URL]
    uv run python scripts/try_api.py --seed-only     # only the test rows (plus two demo proposals) for the admin panel
    uv run python scripts/try_api.py --cleanup       # only delete the test rows

Set-up (with SUPABASE_DB_URL, the owner): a test account and a test digest dated 2000-01-01 with three items.
The test account is 'paused', so a scheduled agent run never tries to read it.
Then, through PostgresApiStore: summary -> digests list and detail -> items filters and pagination -> verdicts
(set, idempotent, back to pending, missing ids, reviewed_since) -> accounts with stats -> manual edits, blocked
while a proposal is pending -> proposals list, detail and decision -> manual add.

The store connects with --store-url, by default HARCERZ_API_DB_URL (the restricted harcerz_api role,
sql/api_role.sql), which falls back to SUPABASE_DB_URL. When that is not the owner URL, it also checks the role's
limits: every write the API doesn't need must fail, and the role's statement_timeout is set.
Set-up and clean-up always use SUPABASE_DB_URL.

--seed-only also adds two pending demo proposals for trying the DBS admin panel: an 'add' proposal for a second,
'candidate' test account and a 'remove' proposal for the paused one. Accepting the 'add' proposal makes that fake
account active, and a scheduled agent run would then try to read it: run --cleanup soon after testing.
"""

import argparse
from datetime import UTC, date, datetime, timedelta

import psycopg
from psycopg.types.json import Jsonb

from harcerz_zwiadowca import config
from harcerz_zwiadowca.accounts import PendingProposalError
from harcerz_zwiadowca.api_store import PostgresApiStore, group_items_by_story
from harcerz_zwiadowca.publish import SupabasePublisher

TEST_DATE = date(2000, 1, 1)
PREFIX = "https://facebook.com/harcerz-zwiadowca-test-api"
ACCOUNT = PREFIX + "-account"
CANDIDATE = PREFIX + "-candidate"
POSTS = [f"https://facebook.com/harcerz-zwiadowca-test-api-account/posts/{n}" for n in (1, 2, 3)]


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


def seed_demo_proposals(conn, account_id: int) -> None:
    """Two pending proposals shaped like the agent's (review.discovery_record() and the clean-up evidence)."""
    today = date.today()
    discovery = {
        "checked_on": today.isoformat(),
        "score": 3.5,
        "found_via": {"mentions": 2, "selected_mentions": 1, "mentioned_in": [f"facebook:{POSTS[0]}"],
                      "search_queries": ["test api: dzieci i smartfony"]},
        "check": {
            "verdict": "candidate", "posts": 12, "relevant_posts": 2, "max_relevance": 9,
            "latest_post": f"{today - timedelta(days=2)}T10:00:00+00:00",
            "examples": [
                {"url": f"{CANDIDATE}/posts/1", "relevance": 9, "reason": "Test: badanie o smartfonach w szkołach",
                 "excerpt": "Fragment testowego posta numer 1 (scripts/try_api.py)."},
                {"url": f"{CANDIDATE}/posts/2", "relevance": 7, "reason": "Test: apel rodziców",
                 "excerpt": "Fragment testowego posta numer 2 (scripts/try_api.py)."},
            ],
        },
    }
    candidate_id = conn.execute(
        "INSERT INTO accounts (platform, url, name, status, source, discovery) "
        "VALUES ('facebook', %s, 'Test API kandydat', 'candidate', 'discovered', %s) RETURNING id",
        (CANDIDATE, Jsonb(discovery)),
    ).fetchone()[0]
    conn.execute("INSERT INTO account_proposals (account_id, kind, reason, evidence) VALUES (%s, 'add', 'discovered', %s)",
                 (candidate_id, Jsonb(discovery)))
    evidence = {"checks": 20, "ok_checks": 19, "ok_rate": 0.95, "failed_in_a_row": 0, "new_posts": 40, "relevant_posts": 6,
                "digest_items": 6, "selected": 0, "rejected": 6, "last_checked_at": f"{today - timedelta(days=1)}T08:00:00+00:00",
                "window_days": config.HARCERZ_REVIEW_WINDOW_DAYS,
                "since": (today - timedelta(days=config.HARCERZ_REVIEW_WINDOW_DAYS)).isoformat()}
    conn.execute("INSERT INTO account_proposals (account_id, kind, reason, evidence) VALUES (%s, 'remove', 'not_selected', %s)",
                 (account_id, Jsonb(evidence)))
    print(f"   demo proposals: add for account {candidate_id} (candidate), remove for account {account_id}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="leave the test rows in Supabase")
    parser.add_argument("--store-url", help="connection string for the store (default: HARCERZ_API_DB_URL, else SUPABASE_DB_URL)")
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--seed-only", action="store_true", help="create the test rows and exit (no checks, no clean-up)")
    only.add_argument("--cleanup", action="store_true", help="only delete the test rows")
    args = parser.parse_args()

    store_url = args.store_url or config.HARCERZ_API_DB_URL
    restricted = store_url != config.SUPABASE_DB_URL
    store = PostgresApiStore(store_url)
    with psycopg.connect(config.SUPABASE_DB_URL, autocommit=True) as owner:
        if args.cleanup:
            cleanup(owner)
            print("test rows deleted")
            return
        account_id, digest_id, item_ids = seed(owner)
        print(f"0. set-up: account {account_id} (paused), digest {digest_id} ({TEST_DATE}), items {item_ids}",
              "| store:", "restricted role" if restricted else "owner")
        if args.seed_only:
            seed_demo_proposals(owner, account_id)
            print("left in Supabase; delete with --cleanup")
            return
        try:
            check(store, PostgresApiStore(config.SUPABASE_DB_URL), account_id, restricted)
        finally:
            if not args.keep:
                cleanup(owner)
                print("test rows deleted")
    print("OK")


def check(store: PostgresApiStore, owner: PostgresApiStore, account_id: int, restricted: bool) -> None:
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
        check_role_limits(store, d["id"], account_id, a, prop["id"])


# Writes the API never makes: each must fail for the harcerz_api role (sql/api_role.sql)
FORBIDDEN = (
    ("delete an account", "DELETE FROM accounts WHERE id = %(account)s"),
    ("delete a digest item", "DELETE FROM digest_items WHERE id = %(item)s"),
    ("insert a digest item", "INSERT INTO digest_items (digest_id, platform, url) VALUES (%(digest)s, 'x', 'x')"),
    ("change a digest", "UPDATE digests SET headline = 'x' WHERE id = %(digest)s"),
    ("change an item's excerpt", "UPDATE digest_items SET excerpt = 'x' WHERE id = %(item)s"),
    ("insert a proposal", "INSERT INTO account_proposals (account_id, kind, reason) VALUES (%(account)s, 'remove', 'x')"),
    ("change a proposal's reason", "UPDATE account_proposals SET reason = 'x' WHERE id = %(proposal)s"),
    ("change discovery data", "UPDATE accounts SET discovery = '{}' WHERE id = %(account)s"),
    ("insert an account check", "INSERT INTO account_checks (account_id, checked_at, status) VALUES (%(account)s, now(), 'ok')"),
)


def check_role_limits(store: PostgresApiStore, digest_id: int, account_id: int, item_id: int, proposal_id: int) -> None:
    ids = {"digest": digest_id, "account": account_id, "item": item_id, "proposal": proposal_id}
    for n, (label, sql) in enumerate(FORBIDDEN, 10):
        try:
            with store._cursor() as cur:  # one transaction each: a refused statement aborts it
                cur.execute(sql, ids)
                if cur.rowcount > 0:
                    raise AssertionError(f"the API role could {label}")
                raise AssertionError(f"the API role could try to {label} (0 rows: RLS, not a grant, stopped it)")
        except psycopg.errors.InsufficientPrivilege:
            print(f"{n}. API role can't {label}")
    with store._cursor() as cur:
        cur.execute("SHOW statement_timeout")
        timeout = cur.fetchone()["statement_timeout"]
    print(f"{n + 1}. API role statement_timeout: {timeout}")
    assert timeout == "10s", "run sql/api_role.sql: the role's settings are missing"


if __name__ == "__main__":
    main()
