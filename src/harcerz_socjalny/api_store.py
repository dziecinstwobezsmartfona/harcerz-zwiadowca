"""What the HTTP API reads from Supabase: digests with their items, the items queue for downstream agents,
accounts with their stats, proposals and a summary for the panel. Writes (verdicts, decisions, account edits)
are inherited from PostgresAccountStore, so the API and scripts/accounts.py share one copy of the rules.

No agent imports here: this module runs in the API container (see tests/test_stats.py).

Lists are keyset-paginated: each method returns a Page with at most `limit` rows and the sort key to continue
after (`next_key`, None on the last page). The API turns that key into an opaque cursor.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from . import config
from .accounts import PostgresAccountStore
from .stats import ReviewSettings, account_performance, removal_reason

ITEM_COLUMNS = """
    i.id, i.digest_id, d.digest_date, i.account_id, a.name AS account_name, i.platform, i.author, i.url,
    i.posted_at, i.excerpt, i.category, i.relevance, i.story_title, i.review_status, i.reviewed_at
"""
ITEM_FROM = "digest_items i JOIN digests d ON d.id = i.digest_id LEFT JOIN accounts a ON a.id = i.account_id"

PROPOSAL_COLUMNS = """
    p.id, p.kind, p.reason, p.evidence, p.status, p.created_at, p.decided_at, p.account_id,
    a.platform AS account_platform, a.url AS account_url, a.name AS account_name, a.status AS account_status
"""


@dataclass
class Page:
    rows: list[dict[str, Any]]
    next_key: Any = None  # sort key of the last row when there are more rows, else None


def _page(rows: list[dict[str, Any]], limit: int, key) -> Page:
    """`rows` was fetched with LIMIT limit + 1: the extra row only tells whether there is a next page."""
    if len(rows) > limit:
        rows = rows[:limit]
        return Page(rows, key(rows[-1]))
    return Page(rows)


def group_items_by_story(stories: list[dict[str, Any]], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The digest's stories in their order, each with its items (by story_title, most relevant first).
    Items whose story_title matches no story end up in a last group with title None."""
    by_title: dict[str | None, list[dict[str, Any]]] = {}
    for it in items:
        by_title.setdefault(it.get("story_title"), []).append(it)
    for group in by_title.values():
        group.sort(key=lambda it: (-(it.get("relevance") or 0), it["id"]))
    groups, seen = [], set()
    for story in stories or []:
        title = story.get("title")
        if title in seen:
            continue
        seen.add(title)
        groups.append({**{k: v for k, v in story.items() if k != "urls"}, "items": by_title.get(title, [])})
    orphans = [it for title, group in by_title.items() if title not in seen for it in group]
    if orphans:
        groups.append({"title": None, "summary": None, "items": orphans})
    return groups


class PostgresApiStore(PostgresAccountStore):
    # ------------------------------------------------------------------ summary

    def summary(self, window_days: int | None = None) -> dict[str, Any]:
        """Counts for the panel's overview and nav badge. Pending items only from digests in the review window."""
        window_days = window_days or config.HARCERZ_REVIEW_WINDOW_DAYS
        since = date.today() - timedelta(days=window_days)
        with self._cursor() as cur:
            cur.execute(
                "SELECT count(*) AS n FROM digest_items i JOIN digests d ON d.id = i.digest_id "
                "WHERE i.review_status = 'pending' AND d.digest_date >= %s",
                (since,),
            )
            pending_items = cur.fetchone()["n"]
            cur.execute("SELECT kind, count(*) AS n FROM account_proposals WHERE status = 'pending' GROUP BY kind")
            proposals = {r["kind"]: r["n"] for r in cur.fetchall()}
            cur.execute("SELECT id, digest_date, headline, langsmith_trace_url FROM digests ORDER BY digest_date DESC LIMIT 1")
            latest = cur.fetchone()
        return {
            "pending_items": pending_items,
            "review_window_days": window_days,
            "pending_since": since,
            "pending_proposals": {"add": proposals.get("add", 0), "remove": proposals.get("remove", 0)},
            "latest_digest": latest,
        }

    # ------------------------------------------------------------------ digests

    def list_digests(self, limit: int = 50, before: date | None = None) -> Page:
        """Newest first, with item counts per review status. `before`: continue after this digest_date."""
        with self._cursor() as cur:
            cur.execute(
                """
                SELECT d.id, d.digest_date, d.headline, d.stats, d.langsmith_trace_url,
                    count(i.id) FILTER (WHERE i.review_status = 'pending')  AS pending,
                    count(i.id) FILTER (WHERE i.review_status = 'selected') AS selected,
                    count(i.id) FILTER (WHERE i.review_status = 'rejected') AS rejected
                FROM digests d LEFT JOIN digest_items i ON i.digest_id = d.id
                WHERE %(before)s::date IS NULL OR d.digest_date < %(before)s
                GROUP BY d.id ORDER BY d.digest_date DESC LIMIT %(limit)s
                """,
                {"before": before, "limit": limit + 1},
            )
            rows = cur.fetchall()
        return _page(rows, limit, lambda r: r["digest_date"])

    def get_digest(self, digest_id: int | None = None, digest_date: date | None = None) -> dict[str, Any] | None:
        """One digest (by id or by date) with all its items in "items", or None."""
        with self._cursor() as cur:
            if digest_id is not None:
                cur.execute("SELECT * FROM digests WHERE id = %s", (digest_id,))
            else:
                cur.execute("SELECT * FROM digests WHERE digest_date = %s", (digest_date,))
            digest = cur.fetchone()
            if digest is None:
                return None
            cur.execute(f"SELECT {ITEM_COLUMNS} FROM {ITEM_FROM} WHERE i.digest_id = %s ORDER BY i.id", (digest["id"],))
            return {**digest, "items": cur.fetchall()}

    # ------------------------------------------------------------------ items

    def list_items(
        self,
        *,
        review_status: str | None = None,
        digest_id: int | None = None,
        account_id: int | None = None,
        category: str | None = None,
        min_relevance: int | None = None,
        since: date | None = None,
        until: date | None = None,
        reviewed_since: datetime | None = None,
        after: Any = None,
        limit: int = 50,
    ) -> Page:
        """Digest items across digests. since/until filter the digest date.

        Order: newest first (key: id). With `reviewed_since` (downstream agents polling for new verdicts) the
        order is oldest verdict first (key: [reviewed_at, id]), so an agent can keep its own watermark."""
        where, args = [], {"limit": limit + 1}
        for column, name, value in (
            ("i.review_status", "review_status", review_status),
            ("i.digest_id", "digest_id", digest_id),
            ("i.account_id", "account_id", account_id),
            ("i.category", "category", category),
        ):
            if value is not None:
                where.append(f"{column} = %({name})s")
                args[name] = value
        for condition, name, value in (
            ("i.relevance >= %(min_relevance)s", "min_relevance", min_relevance),
            ("d.digest_date >= %(since)s", "since", since),
            ("d.digest_date <= %(until)s", "until", until),
            ("i.reviewed_at >= %(reviewed_since)s", "reviewed_since", reviewed_since),
        ):
            if value is not None:
                where.append(condition)
                args[name] = value
        if reviewed_since is not None:
            if after is not None:
                where.append("(i.reviewed_at, i.id) > (%(after_at)s::timestamptz, %(after_id)s)")
                args["after_at"], args["after_id"] = after
            order, key = "i.reviewed_at, i.id", lambda r: [r["reviewed_at"].isoformat(), r["id"]]
        else:
            if after is not None:
                where.append("i.id < %(after_id)s")
                args["after_id"] = after
            order, key = "i.id DESC", lambda r: r["id"]
        sql = f"SELECT {ITEM_COLUMNS} FROM {ITEM_FROM}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        with self._cursor() as cur:
            cur.execute(f"{sql} ORDER BY {order} LIMIT %(limit)s", args)
            rows = cur.fetchall()
        return _page(rows, limit, key)

    def get_items(self, item_ids: list[int]) -> list[dict[str, Any]]:
        if not item_ids:
            return []
        with self._cursor() as cur:
            cur.execute(f"SELECT {ITEM_COLUMNS} FROM {ITEM_FROM} WHERE i.id = ANY(%s) ORDER BY i.id", (list(item_ids),))
            return cur.fetchall()

    # ------------------------------------------------------------------ accounts

    def find_accounts(
        self,
        *,
        status: str | None = None,
        platform: str | None = None,
        source: str | None = None,
        after: int | None = None,
        limit: int = 50,
    ) -> Page:
        """Accounts by id, with their stats over the review window (see with_performance)."""
        with self._cursor() as cur:
            cur.execute(
                """
                SELECT * FROM accounts
                WHERE (%(status)s::text IS NULL OR status = %(status)s)
                    AND (%(platform)s::text IS NULL OR platform = %(platform)s)
                    AND (%(source)s::text IS NULL OR source = %(source)s)
                    AND (%(after)s::bigint IS NULL OR id > %(after)s)
                ORDER BY id LIMIT %(limit)s
                """,
                {"status": status, "platform": platform, "source": source, "after": after, "limit": limit + 1},
            )
            rows = cur.fetchall()
        page = _page(rows, limit, lambda r: r["id"])
        page.rows = self.with_performance(page.rows)
        return page

    def find_account(self, account_id: int) -> dict[str, Any] | None:
        """One account with its stats (see with_performance), or None."""
        with self._cursor() as cur:
            cur.execute("SELECT * FROM accounts WHERE id = %s", (account_id,))
            account = cur.fetchone()
        return None if account is None else self.with_performance([account])[0]

    def get_account(self, account_id: int, items_limit: int = 50) -> dict[str, Any] | None:
        """One account with its stats, its checks in the review window, its latest items and all its proposals."""
        account = self.find_account(account_id)
        if account is None:
            return None
        since = date.today() - timedelta(days=config.HARCERZ_REVIEW_WINDOW_DAYS)
        with self._cursor() as cur:
            cur.execute(
                "SELECT checked_at, status, new_posts, relevant_posts, digest_items FROM account_checks "
                "WHERE account_id = %s AND checked_at >= %s ORDER BY checked_at DESC",
                (account_id, since),
            )
            checks = cur.fetchall()
            cur.execute(
                f"SELECT {ITEM_COLUMNS} FROM {ITEM_FROM} WHERE i.account_id = %s ORDER BY i.id DESC LIMIT %s",
                (account_id, items_limit),
            )
            items = cur.fetchall()
            cur.execute(
                f"SELECT {PROPOSAL_COLUMNS} FROM account_proposals p JOIN accounts a ON a.id = p.account_id "
                "WHERE p.account_id = %s ORDER BY p.created_at DESC, p.id DESC",
                (account_id,),
            )
            proposals = cur.fetchall()
        return {**account, "checks": checks, "items": items, "proposals": proposals}

    def with_performance(self, accounts: list[dict[str, Any]], today: date | None = None) -> list[dict[str, Any]]:
        """Add to each account the review's view of it: "performance" (stats.account_performance over the review
        window, plus ok_rate), "at_risk_reason" (what the next clean-up would propose for an active account) and
        "pending_proposal" ({id, kind} or None). Same queries and rules as review.py."""
        if not accounts:
            return []
        s = ReviewSettings()
        since = (today or date.today()) - timedelta(days=s.window_days)
        ids = [a["id"] for a in accounts]
        perf = account_performance(accounts, self.checks_since(since, ids), self.reviewed_items_since(since, ids))
        pending = self.pending_proposals_for(ids)
        result = []
        for a in accounts:
            p = perf[a["id"]]
            p["ok_rate"] = round(p["ok_checks"] / p["checks"], 3) if p["checks"] else None
            risk = removal_reason(p, s) if a["status"] == "active" else None
            result.append({**a, "performance": p, "at_risk_reason": risk, "pending_proposal": pending.get(a["id"])})
        return result

    def pending_proposals_for(self, account_ids: list[int]) -> dict[int, dict[str, Any]]:
        with self._cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (account_id) account_id, id, kind FROM account_proposals "
                "WHERE status = 'pending' AND account_id = ANY(%s) ORDER BY account_id, id",
                (account_ids,),
            )
            return {r["account_id"]: {"id": r["id"], "kind": r["kind"]} for r in cur.fetchall()}

    # ------------------------------------------------------------------ proposals

    def find_proposals(
        self, *, status: str | None = "pending", kind: str | None = None, after: int | None = None, limit: int = 50
    ) -> Page:
        """Proposals with their account, oldest first (the order they wait in)."""
        with self._cursor() as cur:
            cur.execute(
                f"""
                SELECT {PROPOSAL_COLUMNS} FROM account_proposals p JOIN accounts a ON a.id = p.account_id
                WHERE (%(status)s::text IS NULL OR p.status = %(status)s)
                    AND (%(kind)s::text IS NULL OR p.kind = %(kind)s)
                    AND (%(after)s::bigint IS NULL OR p.id > %(after)s)
                ORDER BY p.id LIMIT %(limit)s
                """,
                {"status": status, "kind": kind, "after": after, "limit": limit + 1},
            )
            rows = cur.fetchall()
        return _page(rows, limit, lambda r: r["id"])

    def get_proposal(self, proposal_id: int) -> dict[str, Any] | None:
        with self._cursor() as cur:
            cur.execute(
                f"SELECT {PROPOSAL_COLUMNS} FROM account_proposals p JOIN accounts a ON a.id = p.account_id WHERE p.id = %s",
                (proposal_id,),
            )
            return cur.fetchone()
