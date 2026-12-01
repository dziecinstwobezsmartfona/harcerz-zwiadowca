"""Publish the daily digest to Supabase Postgres (tables in sql/schema.sql), with a local outbox as fallback.

If Supabase can't be reached, the digest is written to the outbox (one JSON file per run) and sent
on a later run, oldest first. A queued digest counts as published: it will reach readers, just later.

One digest per day (digests.digest_date is unique). A later run on the same day extends it: its items are added
(a URL already in the digest is skipped), its stories and ideas go first (titles already there are skipped), and the
headline, summary, stats and trace link become the latest run's. Nothing is deleted, so item ids stay stable and
sending the same digest twice (outbox) changes nothing. A "no news" digest never touches one that already exists.
The run's account checks are always stored (account_checks).
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from langsmith import traceable

log = logging.getLogger(__name__)

Outcome = Literal["inserted", "extended", "kept_existing"]
Publisher = Callable[[dict[str, Any]], Outcome]  # takes a publication, raises if it couldn't publish

DIGEST_FIELDS = ("digest_date", "headline", "summary", "stories", "ideas", "stats", "langsmith_trace_url")
ITEM_FIELDS = ("platform", "author", "url", "posted_at", "excerpt", "category", "relevance", "story_title")


class PublishError(RuntimeError):
    pass


def has_news(publication: dict[str, Any]) -> bool:
    return bool(publication.get("items"))


def _timestamp(value: Any) -> str | None:
    """posted_at comes from the model: keep it only if Postgres will accept it, so one bad date
    can't block the whole digest."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).isoformat()
    except ValueError:
        return None


def _relevance(value: Any) -> int | None:
    try:
        return min(10, max(0, int(value)))
    except (TypeError, ValueError):
        return None


def digest_row(publication: dict[str, Any]) -> dict[str, Any]:
    """The digests row. jsonb columns are passed as JSON text."""
    row = {k: publication.get(k) for k in DIGEST_FIELDS}
    row["stories"] = json.dumps(publication.get("stories") or [], ensure_ascii=False)
    row["ideas"] = json.dumps(publication.get("ideas") or [], ensure_ascii=False)
    row["stats"] = json.dumps(publication.get("stats") or {}, ensure_ascii=False, default=str)
    return row


def merge_by_title(new: list[dict[str, Any]], old: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The new run's stories (or ideas) first, then the ones already in the digest; a title already there is skipped,
    so the items grouped under it keep their story and a resent digest adds nothing."""
    old_titles = {o.get("title") for o in old}
    added = []
    for n in new:
        if n.get("title") not in old_titles and n.get("title") not in {a.get("title") for a in added}:
            added.append(n)
    return added + list(old)


def item_rows(publication: dict[str, Any]) -> list[dict[str, Any]]:
    """The digest_items rows (without digest_id). Items need a URL, and a URL appears once per digest."""
    rows, urls = [], set()
    for it in publication.get("items") or []:
        url = it.get("url")
        if not url or url in urls:
            continue
        urls.add(url)
        row = {k: it.get(k) for k in ITEM_FIELDS}
        row["platform"] = row["platform"] or "unknown"
        row["account_url"] = it.get("account_url")  # links the item to its account in Supabase
        row["posted_at"] = _timestamp(row["posted_at"])
        row["relevance"] = _relevance(row["relevance"])
        rows.append(row)
    return rows


CHECK_STATUSES = ("ok", "blocked", "error")


def check_rows(publication: dict[str, Any]) -> list[dict[str, Any]]:
    """The account_checks rows. Older outbox files have none."""
    rows = []
    for c in publication.get("account_checks") or []:
        if not c.get("account_url") or not c.get("checked_at"):
            continue
        rows.append(
            {
                "platform": c.get("platform") or "facebook",
                "account_url": c["account_url"],
                "checked_at": c["checked_at"],
                "status": c.get("status") if c.get("status") in CHECK_STATUSES else "error",
                "new_posts": int(c.get("new_posts") or 0),
                "relevant_posts": int(c.get("relevant_posts") or 0),
                "digest_items": int(c.get("digest_items") or 0),
            }
        )
    return rows


class SupabasePublisher:
    """Writes one digest, its items and the run's account checks in a single transaction."""

    def __init__(self, db_url: str | None, connect_timeout: int = 15):
        self.db_url = db_url
        self.connect_timeout = connect_timeout

    @traceable(name="publish_to_supabase", run_type="tool")
    def __call__(self, publication: dict[str, Any]) -> Outcome:
        if not self.db_url:
            raise PublishError("SUPABASE_DB_URL is not set")
        import psycopg  # imported here so tests don't need it

        row = digest_row(publication)
        with psycopg.connect(self.db_url, connect_timeout=self.connect_timeout) as conn, conn.cursor() as cur:
            # The checks are stored even when the digest itself is kept: the review needs every run
            checks = check_rows(publication)
            if checks:
                cur.executemany(
                    """
                    INSERT INTO account_checks (account_id, checked_at, status, new_posts, relevant_posts, digest_items)
                    SELECT a.id, %(checked_at)s, %(status)s, %(new_posts)s, %(relevant_posts)s, %(digest_items)s
                    FROM accounts a WHERE a.platform = %(platform)s AND a.url = %(account_url)s
                    ON CONFLICT (account_id, checked_at) DO NOTHING
                    """,
                    checks,
                )
            cur.execute("SELECT id, stories, ideas FROM digests WHERE digest_date = %(digest_date)s FOR UPDATE", row)
            existing = cur.fetchone()
            if existing and not has_news(publication):
                return "kept_existing"
            if existing:
                digest_id, old_stories, old_ideas = existing
                merged = {
                    "stories": json.dumps(merge_by_title(publication.get("stories") or [], old_stories or []),
                                          ensure_ascii=False),
                    "ideas": json.dumps(merge_by_title(publication.get("ideas") or [], old_ideas or []), ensure_ascii=False),
                }
                cur.execute(
                    """
                    UPDATE digests SET headline = %(headline)s, summary = %(summary)s,
                        stories = %(stories)s::jsonb, ideas = %(ideas)s::jsonb, stats = %(stats)s::jsonb,
                        langsmith_trace_url = %(langsmith_trace_url)s, updated_at = now()
                    WHERE id = %(id)s
                    """,
                    {**row, **merged, "id": digest_id},
                )
                # nothing is deleted: the day's earlier items stay next to the new ones (same URL: skipped below)
            else:
                cur.execute(
                    """
                    INSERT INTO digests (digest_date, headline, summary, stories, ideas, stats, langsmith_trace_url)
                    VALUES (%(digest_date)s, %(headline)s, %(summary)s, %(stories)s::jsonb, %(ideas)s::jsonb,
                        %(stats)s::jsonb, %(langsmith_trace_url)s)
                    RETURNING id
                    """,
                    row,
                )
                digest_id = cur.fetchone()[0]
            items = [{**r, "digest_id": digest_id} for r in item_rows(publication)]
            if items:
                cur.executemany(
                    """
                    INSERT INTO digest_items (digest_id, account_id, platform, author, url, posted_at, excerpt,
                        category, relevance, story_title)
                    VALUES (%(digest_id)s,
                        (SELECT id FROM accounts WHERE platform = %(platform)s AND url = %(account_url)s),
                        %(platform)s, %(author)s, %(url)s, %(posted_at)s, %(excerpt)s,
                        %(category)s, %(relevance)s, %(story_title)s)
                    ON CONFLICT (digest_id, url) DO NOTHING
                    """,
                    items,
                )
        return "extended" if existing else "inserted"


class Outbox:
    """Digests waiting to be published: <digest_date>_run<run_id>.json, sent in name order (oldest first)."""

    def __init__(self, directory: Path):
        self.dir = directory

    def pending(self) -> list[Path]:
        return sorted(self.dir.glob("*.json")) if self.dir.exists() else []

    def put(self, publication: dict[str, Any], run_id: int) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{publication['digest_date']}_run{run_id:06d}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(publication, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        tmp.replace(path)  # never leave a half-written file in the queue
        return path


@dataclass
class PublishResult:
    published_to: str  # "supabase" or "outbox:<path>"
    outcome: Outcome | None = None  # None when queued
    flushed: list[str] = field(default_factory=list)  # outbox files sent during this run
    errors: list[str] = field(default_factory=list)


@traceable(name="flush_outbox")
def flush_outbox(outbox: Outbox, publisher: Publisher) -> tuple[list[str], list[str]]:
    """Send queued digests, oldest first. A file is deleted only after its digest is committed.
    Stops at the first failure so the order is kept. Returns (sent file names, errors)."""
    sent = []
    for path in outbox.pending():
        try:
            publisher(json.loads(path.read_text(encoding="utf-8")))
        except Exception as e:
            log.warning("outbox: %s not sent: %s", path.name, e)
            return sent, [f"outbox {path.name}: {type(e).__name__}: {e}"]
        path.unlink()
        sent.append(path.name)
    return sent, []


def publish_with_fallback(publication: dict[str, Any], run_id: int, publisher: Publisher, outbox: Outbox) -> PublishResult:
    """Flush the outbox, then publish. If anything is still queued, today's digest is queued behind it,
    so an older digest can never overwrite a newer one."""
    flushed, errors = flush_outbox(outbox, publisher)
    if not errors:
        try:
            outcome = publisher(publication)
            return PublishResult("supabase", outcome, flushed)
        except Exception as e:
            log.warning("publishing failed, queued in the outbox: %s", e)
            errors.append(f"publish: {type(e).__name__}: {e}")
    path = outbox.put(publication, run_id)
    return PublishResult(f"outbox:{path}", None, flushed, errors)
