"""The agent's long-term memory: a local SQLite file (data/memory.db by default).

It remembers the posts it has already seen, which stories the digests already covered, accounts that
relevant posts shared or mentioned (for discovery), and a log of runs.
The accounts table is a local copy of the accounts in Supabase (the source of truth, see accounts.py),
refreshed at the start of every run, so the agent can still run when Supabase is down.
Without Supabase (test mode) it is filled from config/accounts.yaml.
"""

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from . import platforms
from .dedupe import account_key, content_hash, normalize_url
from .models import Post

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id              INTEGER PRIMARY KEY,
    platform        TEXT NOT NULL,
    url             TEXT NOT NULL,                   -- normalized profile/page URL (the account's identity)
    name            TEXT,
    status          TEXT NOT NULL DEFAULT 'active',  -- see accounts.ACCOUNT_STATUSES; only 'active' is read
    source          TEXT NOT NULL DEFAULT 'seed',    -- seed | manual | discovered
    note            TEXT,
    added_at        TEXT NOT NULL,
    last_checked_at TEXT,
    fail_count      INTEGER NOT NULL DEFAULT 0,
    UNIQUE (platform, url)
);

CREATE TABLE IF NOT EXISTS seen_items (
    item_key        TEXT PRIMARY KEY,                -- normalized post URL, or 'hash:<content_hash>' without a URL
    content_hash    TEXT,
    platform        TEXT NOT NULL,
    author          TEXT,
    posted_at       TEXT,
    first_seen_at   TEXT NOT NULL,
    relevance       INTEGER,                         -- 0-10, filled in by the analysis step
    published_on    TEXT                             -- digest date it was published in, if any
);
CREATE INDEX IF NOT EXISTS idx_seen_items_hash ON seen_items (content_hash);

CREATE TABLE IF NOT EXISTS stories (
    id              INTEGER PRIMARY KEY,
    digest_date     TEXT NOT NULL,
    title           TEXT NOT NULL,
    summary         TEXT
);
CREATE INDEX IF NOT EXISTS idx_stories_date ON stories (digest_date);

CREATE TABLE IF NOT EXISTS mentions (
    item_key        TEXT NOT NULL,                   -- the relevant post that shared or mentioned the account
    account_url     TEXT NOT NULL,                   -- normalized URL of the mentioned account
    name            TEXT,
    platform        TEXT NOT NULL,
    relevance       INTEGER,
    seen_on         TEXT NOT NULL,                   -- digest date of the run that saw the post
    PRIMARY KEY (item_key, account_url)
);
CREATE INDEX IF NOT EXISTS idx_mentions_seen_on ON mentions (seen_on);

CREATE TABLE IF NOT EXISTS feeds (
    account_url     TEXT PRIMARY KEY,                -- a web account (platforms/web.py)
    feed_url        TEXT NOT NULL,                   -- its RSS/Atom feed, found by feeds.discover_feed
    found_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listings (
    account_url     TEXT PRIMARY KEY,                -- a web account without a feed
    listing_url     TEXT NOT NULL,                   -- the page whose links gave its articles (feeds.read_listing)
    found_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id              INTEGER PRIMARY KEY,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL DEFAULT 'running', -- running | ok | failed
    stats           TEXT,                            -- JSON
    trace_url       TEXT
);
"""


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class Memory:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Memory":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ accounts

    def add_account(
        self,
        platform: str,
        url: str,
        *,
        name: str | None = None,
        note: str | None = None,
        status: str = "active",
        source: str = "manual",
    ) -> tuple[int, bool]:
        """Add an account if it's new. Returns (account id, True if it was added).
        The URL is stored by the platform's account rule; ValueError for a link that isn't an account."""
        platform = platform.strip().lower()
        key = platforms.account_url(platform, url)
        row = self.db.execute("SELECT id FROM accounts WHERE platform=? AND url=?", (platform, key)).fetchone()
        if row:
            # keep the status (you may have paused it); refresh name/note if given
            self.db.execute(
                "UPDATE accounts SET name=COALESCE(?, name), note=COALESCE(?, note) WHERE id=?",
                (name, note, row["id"]),
            )
            self.db.commit()
            return row["id"], False
        cur = self.db.execute(
            "INSERT INTO accounts (platform, url, name, status, source, note, added_at) VALUES (?,?,?,?,?,?,?)",
            (platform, key, name, status, source, note, now_iso()),
        )
        self.db.commit()
        return int(cur.lastrowid), True

    def import_accounts(self, yaml_path: str | Path) -> int:
        """Add the accounts listed in config/accounts.yaml. Returns how many were new."""
        data = yaml.safe_load(Path(yaml_path).read_text(encoding="utf-8")) or {}
        added = 0
        for acc in data.get("accounts") or []:
            _, is_new = self.add_account(
                acc["platform"], acc["url"], name=acc.get("name"), note=acc.get("note"), source="seed"
            )
            added += is_new
        return added

    def sync_accounts(self, accounts: list[dict[str, Any]]) -> int:
        """Make the local accounts match Supabase: same name, note, status and source; new accounts are added,
        accounts missing from Supabase are marked 'removed'. Local check times and fail counts are kept.
        An empty list changes nothing (Supabase not set up yet). Returns how many accounts were synced."""
        if not accounts:
            return 0
        remote = set()
        for acc in accounts:
            key = normalize_url(acc["url"])
            platform = acc["platform"].strip().lower()
            remote.add((platform, key))
            self.db.execute(
                """
                INSERT INTO accounts (platform, url, name, status, source, note, added_at) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT (platform, url) DO UPDATE SET
                    name = excluded.name, note = excluded.note, status = excluded.status, source = excluded.source
                """,
                (platform, key, acc.get("name"), acc["status"], acc.get("source") or "manual", acc.get("note"),
                 str(acc.get("added_at") or now_iso())),
            )
        for row in self.db.execute("SELECT id, platform, url FROM accounts").fetchall():
            if (row["platform"], row["url"]) not in remote:
                self.db.execute("UPDATE accounts SET status='removed' WHERE id=?", (row["id"],))
        self.db.commit()
        return len(remote)

    def set_account_status(self, account_id: int, status: str) -> bool:
        cur = self.db.execute("UPDATE accounts SET status=? WHERE id=?", (status, account_id))
        self.db.commit()
        return cur.rowcount > 0

    def list_accounts(self, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            rows = self.db.execute("SELECT * FROM accounts WHERE status=? ORDER BY platform, url", (status,))
        else:
            rows = self.db.execute("SELECT * FROM accounts ORDER BY status, platform, url")
        return [dict(r) for r in rows]

    def accounts_due(self, limit: int = 50, platforms: list[str] | None = None) -> list[dict[str, Any]]:
        """Active accounts, least recently checked first (never-checked accounts come first)."""
        sql = "SELECT * FROM accounts WHERE status='active'"
        args: list[Any] = []
        if platforms:
            sql += f" AND platform IN ({','.join('?' * len(platforms))})"
            args += platforms
        sql += " ORDER BY last_checked_at IS NOT NULL, last_checked_at LIMIT ?"
        return [dict(r) for r in self.db.execute(sql, (*args, limit))]

    def mark_checked(self, account_id: int, *, ok: bool) -> None:
        if ok:
            self.db.execute("UPDATE accounts SET last_checked_at=?, fail_count=0 WHERE id=?", (now_iso(), account_id))
        else:
            self.db.execute(
                "UPDATE accounts SET last_checked_at=?, fail_count=fail_count+1 WHERE id=?", (now_iso(), account_id)
            )
        self.db.commit()

    # ------------------------------------------------------------------ seen posts

    def filter_unseen(self, posts: list[Post], *, platform: str, author: str | None = None) -> list[dict[str, Any]]:
        """Return only posts never seen before (same URL or same text), without duplicates within the batch.

        Each returned item is the post as a dict plus 'item_key', 'content_hash', 'platform' and 'author'
        (the post's own author when it has one, e.g. a paper's journal, else `author`).
        """
        fresh: list[dict[str, Any]] = []
        batch_keys: set[str] = set()
        batch_hashes: set[str] = set()
        for post in posts:
            url_key = normalize_url(post.url)
            text_hash = content_hash(post.text)
            if not url_key and not text_hash:
                continue  # no link and too little text to recognize it again: skip
            item_key = url_key or f"hash:{text_hash}"

            if item_key in batch_keys or (text_hash and text_hash in batch_hashes):
                continue
            if self.db.execute("SELECT 1 FROM seen_items WHERE item_key=?", (item_key,)).fetchone():
                continue
            if text_hash and self.db.execute("SELECT 1 FROM seen_items WHERE content_hash=?", (text_hash,)).fetchone():
                continue

            batch_keys.add(item_key)
            if text_hash:
                batch_hashes.add(text_hash)
            fresh.append(
                {
                    **post.model_dump(),
                    "item_key": item_key,
                    "content_hash": text_hash,
                    "platform": platform,
                    "author": getattr(post, "author", None) or author,  # a paper's journal beats the account name
                }
            )
        return fresh

    def remember_items(self, items: list[dict[str, Any]]) -> None:
        """Store new items (relevant or not) so they're never analysed again.

        Optional keys in each item: 'relevance' (0-10) and 'published_on' (digest date).
        Re-remembering an item updates its relevance / published date.
        """
        ts = now_iso()
        self.db.executemany(
            """
            INSERT INTO seen_items
                (item_key, content_hash, platform, author, posted_at, first_seen_at, relevance, published_on)
            VALUES (:item_key, :content_hash, :platform, :author, :posted_at, :first_seen_at, :relevance, :published_on)
            ON CONFLICT (item_key) DO UPDATE SET
                relevance    = COALESCE(excluded.relevance, seen_items.relevance),
                published_on = COALESCE(excluded.published_on, seen_items.published_on)
            """,
            [
                {
                    "item_key": it["item_key"],
                    "content_hash": it.get("content_hash"),
                    "platform": it["platform"],
                    "author": it.get("author"),
                    "posted_at": it.get("posted_at"),
                    "first_seen_at": ts,
                    "relevance": it.get("relevance"),
                    "published_on": it.get("published_on"),
                }
                for it in items
            ],
        )
        self.db.commit()

    def is_seen_url(self, url: str | None) -> bool:
        """True if a post with this link is already in memory (used to skip posts before the model call)."""
        key = normalize_url(url)
        return bool(key) and self.db.execute("SELECT 1 FROM seen_items WHERE item_key=?", (key,)).fetchone() is not None

    def seen_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM seen_items").fetchone()[0]

    # ------------------------------------------------------------------ mentions (for discovery)

    def remember_mentions(self, seen_on: str | date, items: list[dict[str, Any]]) -> int:
        """Store the accounts that these (relevant) items shared from or mentioned, and the sites they linked to
        (external_link -> a web account). Only references whose link is an account on a known platform are kept
        (with that platform), never the item's own account.
        Returns how many references it found."""
        rows = []
        for it in items:
            refs = list(it.get("mentioned_accounts") or [])
            if it.get("shared_from"):
                refs.append(it["shared_from"])
            if it.get("external_link"):
                refs.append({"name": None, "url": it["external_link"]})  # a linked site: a lead for web discovery
            own = account_key(it.get("account_url"))
            for ref in refs:
                platform = platforms.for_link(ref.get("url"))
                url = platform.account_url(ref.get("url")) if platform else None
                if url and account_key(url) != own:
                    rows.append((it["item_key"], url, ref.get("name"), platform.name, it.get("relevance"), str(seen_on)))
        self.db.executemany(
            """
            INSERT INTO mentions (item_key, account_url, name, platform, relevance, seen_on) VALUES (?,?,?,?,?,?)
            ON CONFLICT (item_key, account_url) DO NOTHING
            """,
            rows,
        )
        self.db.commit()
        return len(rows)

    def recent_mentions(self, since: str | date) -> list[dict[str, Any]]:
        sql = "SELECT * FROM mentions WHERE seen_on >= ? ORDER BY seen_on, item_key"
        return [dict(r) for r in self.db.execute(sql, (str(since),))]

    # ------------------------------------------------------------------ feeds (web accounts)

    def feed_url(self, account_url: str) -> str | None:
        row = self.db.execute("SELECT feed_url FROM feeds WHERE account_url=?", (account_url,)).fetchone()
        return row["feed_url"] if row else None

    def remember_feed(self, account_url: str, feed_url: str) -> None:
        self.db.execute(
            "INSERT INTO feeds (account_url, feed_url, found_at) VALUES (?,?,?) "
            "ON CONFLICT (account_url) DO UPDATE SET feed_url=excluded.feed_url, found_at=excluded.found_at",
            (account_url, feed_url, now_iso()),
        )
        self.db.commit()

    def forget_feed(self, account_url: str) -> None:
        self.db.execute("DELETE FROM feeds WHERE account_url=?", (account_url,))
        self.db.commit()

    def listing_url(self, account_url: str) -> str | None:
        row = self.db.execute("SELECT listing_url FROM listings WHERE account_url=?", (account_url,)).fetchone()
        return row["listing_url"] if row else None

    def remember_listing(self, account_url: str, listing_url: str) -> None:
        self.db.execute(
            "INSERT INTO listings (account_url, listing_url, found_at) VALUES (?,?,?) "
            "ON CONFLICT (account_url) DO UPDATE SET listing_url=excluded.listing_url, found_at=excluded.found_at",
            (account_url, listing_url, now_iso()),
        )
        self.db.commit()

    def forget_listing(self, account_url: str) -> None:
        self.db.execute("DELETE FROM listings WHERE account_url=?", (account_url,))
        self.db.commit()

    # ------------------------------------------------------------------ stories

    def remember_stories(self, digest_date: str | date, stories: list[dict[str, Any]]) -> None:
        """Add a run's stories to its digest date; titles already stored for that date are skipped
        (a later run extends the day's digest, see publish.py)."""
        d = str(digest_date)
        known = {r["title"] for r in self.db.execute("SELECT title FROM stories WHERE digest_date=?", (d,))}
        rows = []
        for s in stories:
            if s["title"] not in known:
                known.add(s["title"])
                rows.append((d, s["title"], s.get("summary")))
        self.db.executemany("INSERT INTO stories (digest_date, title, summary) VALUES (?,?,?)", rows)
        self.db.commit()

    def recent_stories(self, days: int = 21, before: str | date | None = None) -> list[dict[str, Any]]:
        """Stories from the `days` days before `before` (default: up to today, inclusive), newest first."""
        ref = date.fromisoformat(str(before)) if before else date.today()
        since = (ref - timedelta(days=days)).isoformat()
        sql = "SELECT digest_date, title, summary FROM stories WHERE digest_date >= ?"
        args: list[Any] = [since]
        if before:
            sql += " AND digest_date < ?"
            args.append(str(before))
        return [dict(r) for r in self.db.execute(sql + " ORDER BY digest_date DESC, id", args)]

    # ------------------------------------------------------------------ runs

    def start_run(self, trace_url: str | None = None) -> int:
        cur = self.db.execute("INSERT INTO runs (started_at, trace_url) VALUES (?,?)", (now_iso(), trace_url))
        self.db.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, stats: dict[str, Any] | None = None) -> None:
        self.db.execute(
            "UPDATE runs SET finished_at=?, status=?, stats=? WHERE id=?",
            (now_iso(), status, json.dumps(stats or {}, ensure_ascii=False, default=str), run_id),
        )
        self.db.commit()

    def recent_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))]
