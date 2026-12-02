"""Check the account store SQL (accounts.py) end to end on test accounts, then delete them.

    uv run python scripts/try_accounts.py [--keep]

Steps: add an account -> propose removing it -> discover a candidate and a screened-out account ->
proposals can't be duplicated -> accepting and dismissing proposals change the accounts as expected.
"""

import argparse

import psycopg

from harcerz_zwiadowca import config
from harcerz_zwiadowca.accounts import PostgresAccountStore

PREFIX = "https://facebook.com/harcerz-zwiadowca-test-"


def discovered(name: str) -> dict:
    return {"platform": "facebook", "url": PREFIX + name, "name": f"Test {name}",
            "discovery": {"checked_on": "2000-01-01", "score": 3}}


def status(store: PostgresAccountStore, name: str) -> str:
    return next(a["status"] for a in store.list_accounts() if a["url"] == PREFIX + name)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="leave the test rows in Supabase")
    args = parser.parse_args()

    store = PostgresAccountStore(config.SUPABASE_DB_URL)
    with psycopg.connect(config.SUPABASE_DB_URL, autocommit=True) as conn:
        conn.execute("DELETE FROM accounts WHERE url LIKE %s", (PREFIX + "%",))

        acc_id, is_new = store.add_account("facebook", PREFIX + "old", name="Test old", status="paused")
        assert is_new and store.add_account("facebook", PREFIX + "old") == (acc_id, False)
        print("1. account added:", acc_id)

        removal = {"account_id": acc_id, "reason": "inactive", "evidence": {"checks": 7, "new_posts": 0}}
        saved = store.save_review([removal], [discovered("new")], [discovered("weak")])
        print("2. review saved:", saved)
        assert saved == {"remove_proposals": 1, "add_proposals": 1, "screened_out": 1}
        assert status(store, "new") == "candidate" and status(store, "weak") == "screened_out"

        again = store.save_review([removal], [discovered("new"), discovered("weak")], [])
        print("3. same review again:", again)
        assert again == {"remove_proposals": 0, "add_proposals": 1, "screened_out": 0}, \
            "a screened-out account that now passes becomes a candidate; nothing else is duplicated"

        pending = {(p["url"], p["kind"]): p["id"] for p in store.proposals("pending") if p["url"].startswith(PREFIX)}
        print("4. pending proposals:", pending)
        assert len(pending) == 3

        store.decide(pending[(PREFIX + "new", "add")], accept=True)
        store.decide(pending[(PREFIX + "weak", "add")], accept=False)
        store.decide(pending[(PREFIX + "old", "remove")], accept=True)
        print("5. after decisions:", {n: status(store, n) for n in ("new", "weak", "old")})
        assert (status(store, "new"), status(store, "weak"), status(store, "old")) == ("active", "rejected", "removed")
        assert store.decide(pending[(PREFIX + "new", "add")], accept=False) is None, "a decided proposal is final"

        if not args.keep:
            conn.execute("DELETE FROM accounts WHERE url LIKE %s", (PREFIX + "%",))  # proposals go with them
            print("test rows deleted")
    print("OK")


if __name__ == "__main__":
    main()
