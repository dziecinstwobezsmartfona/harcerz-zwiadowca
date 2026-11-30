"""Accounts in Supabase Postgres (tables in sql/schema.sql): the list the front-end edits, the per-run
account checks, the readers' verdicts on digest items, and the agent's add/remove proposals.

The agent never changes an account's status on its own: it only writes proposals, and a human decides.
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Any

from .dedupe import normalize_url

ACCOUNT_STATUSES = ("active", "paused", "candidate", "screened_out", "rejected", "removed")
ACCOUNT_SOURCES = ("seed", "manual", "discovered")

# What a decision on a proposal does to its account: (kind, accepted) -> new status (None: unchanged)
DECISIONS = {
    ("add", True): "active",
    ("add", False): "rejected",
    ("remove", True): "removed",
    ("remove", False): None,
}


class PostgresAccountStore:
    def __init__(self, db_url: str | None, connect_timeout: int = 15):
        if not db_url:
            raise ValueError("SUPABASE_DB_URL is not set")
        self.db_url = db_url
        self.connect_timeout = connect_timeout

    @contextmanager
    def _cursor(self) -> Iterator[Any]:
        """One transaction: committed when the block ends, rolled back on an exception."""
        import psycopg  # imported here so tests don't need it
        from psycopg.rows import dict_row

        with (
            psycopg.connect(self.db_url, connect_timeout=self.connect_timeout) as conn,
            conn.cursor(row_factory=dict_row) as cur,
        ):
            yield cur

    # ------------------------------------------------------------------ accounts

    def list_accounts(self, status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM accounts"
        args: tuple = ()
        if status:
            sql += " WHERE status = %s"
            args = (status,)
        with self._cursor() as cur:
            cur.execute(sql + " ORDER BY status, platform, url", args)
            return cur.fetchall()

    def add_account(
        self,
        platform: str,
        url: str,
        *,
        name: str | None = None,
        note: str | None = None,
        status: str = "active",
        source: str = "manual",
        added_at: str | None = None,
    ) -> tuple[int, bool]:
        """Add an account if it's new; for an existing one only a missing name/note is filled in.
        Returns (account id, True if it was added)."""
        key = normalize_url(url)
        if not key:
            raise ValueError(f"invalid account URL: {url!r}")
        with self._cursor() as cur:
            cur.execute(
                """
                INSERT INTO accounts (platform, url, name, note, status, source, added_at)
                VALUES (%s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, now()))
                ON CONFLICT (platform, url) DO UPDATE SET
                    name = COALESCE(accounts.name, excluded.name), note = COALESCE(accounts.note, excluded.note)
                RETURNING id, (xmax = 0) AS inserted
                """,
                (platform.strip().lower(), key, name, note, status, source, added_at),
            )
            row = cur.fetchone()
            return row["id"], row["inserted"]

    def set_status(self, account_id: int, status: str) -> bool:
        if status not in ACCOUNT_STATUSES:
            raise ValueError(f"unknown status {status!r}, expected one of {ACCOUNT_STATUSES}")
        with self._cursor() as cur:
            cur.execute(
                "UPDATE accounts SET status = %s, status_changed_at = now() WHERE id = %s", (status, account_id)
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------ what the review reads

    def checks_since(self, since: date) -> list[dict[str, Any]]:
        with self._cursor() as cur:
            cur.execute(
                "SELECT account_id, checked_at, status, new_posts, relevant_posts, digest_items "
                "FROM account_checks WHERE checked_at >= %s ORDER BY checked_at",
                (since,),
            )
            return cur.fetchall()

    def reviewed_items_since(self, since: date) -> list[dict[str, Any]]:
        """Digest items from digests on or after `since` that a reader selected or rejected."""
        with self._cursor() as cur:
            cur.execute(
                """
                SELECT i.account_id, i.url, i.review_status, i.story_title, d.digest_date
                FROM digest_items i JOIN digests d ON d.id = i.digest_id
                WHERE d.digest_date >= %s AND i.review_status <> 'pending'
                ORDER BY d.digest_date
                """,
                (since,),
            )
            return cur.fetchall()

    def proposals(self, status: str | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT p.*, a.url, a.name, a.status AS account_status "
            "FROM account_proposals p JOIN accounts a ON a.id = p.account_id"
        )
        args: tuple = ()
        if status:
            sql += " WHERE p.status = %s"
            args = (status,)
        with self._cursor() as cur:
            cur.execute(sql + " ORDER BY p.created_at, p.id", args)
            return cur.fetchall()

    # ------------------------------------------------------------------ what the review writes

    def save_review(
        self,
        removals: list[dict[str, Any]],
        candidates: list[dict[str, Any]],
        screened_out: list[dict[str, Any]],
    ) -> dict[str, int]:
        """Store one review in a single transaction.

        removals:      {"account_id", "reason", "evidence"} -> 'remove' proposals
        candidates:    {"platform", "url", "name", "discovery"} -> 'candidate' accounts with an 'add' proposal
        screened_out:  same shape -> 'screened_out' accounts, so they aren't checked again too soon
        A discovered account only replaces an existing one that is itself 'screened_out'.
        """
        counts = {"remove_proposals": 0, "add_proposals": 0, "screened_out": 0}
        with self._cursor() as cur:
            for r in removals:
                cur.execute(
                    """
                    INSERT INTO account_proposals (account_id, kind, reason, evidence)
                    VALUES (%s, 'remove', %s, %s::jsonb) ON CONFLICT DO NOTHING
                    """,
                    (r["account_id"], r["reason"], _json(r.get("evidence"))),
                )
                counts["remove_proposals"] += cur.rowcount
            for status, accounts in (("candidate", candidates), ("screened_out", screened_out)):
                for c in accounts:
                    cur.execute(
                        """
                        INSERT INTO accounts (platform, url, name, status, source, discovery)
                        VALUES (%s, %s, %s, %s, 'discovered', %s::jsonb)
                        ON CONFLICT (platform, url) DO UPDATE SET
                            status = excluded.status, discovery = excluded.discovery,
                            name = COALESCE(excluded.name, accounts.name), status_changed_at = now()
                        WHERE accounts.status = 'screened_out'
                        RETURNING id
                        """,
                        (c["platform"], c["url"], c.get("name"), status, _json(c.get("discovery"))),
                    )
                    row = cur.fetchone()
                    if row is None:
                        continue  # already known with another status: leave it alone
                    if status == "screened_out":
                        counts["screened_out"] += 1
                        continue
                    cur.execute(
                        """
                        INSERT INTO account_proposals (account_id, kind, reason, evidence)
                        VALUES (%s, 'add', 'discovered', %s::jsonb) ON CONFLICT DO NOTHING
                        """,
                        (row["id"], _json(c.get("discovery"))),
                    )
                    counts["add_proposals"] += cur.rowcount
        return counts

    # ------------------------------------------------------------------ human decisions

    def decide(self, proposal_id: int, accept: bool) -> dict[str, Any] | None:
        """Accept or dismiss a pending proposal and apply it to the account (see DECISIONS).
        Returns the proposal with the account's new status, or None if there is no such pending proposal."""
        with self._cursor() as cur:
            cur.execute(
                "UPDATE account_proposals SET status = %s, decided_at = now() "
                "WHERE id = %s AND status = 'pending' RETURNING *",
                ("accepted" if accept else "dismissed", proposal_id),
            )
            proposal = cur.fetchone()
            if proposal is None:
                return None
            new_status = DECISIONS[(proposal["kind"], accept)]
            if new_status:
                cur.execute(
                    "UPDATE accounts SET status = %s, status_changed_at = now() WHERE id = %s",
                    (new_status, proposal["account_id"]),
                )
            return {**proposal, "account_status": new_status}


def _json(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, default=str)
