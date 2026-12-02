"""The daily run as a LangGraph graph:

    select_accounts -> read_accounts -> dedupe -> triage -> digest -> publish -> remember

Every finished run publishes a digest, even without relevant posts ("no news"), so readers can see it ran.
Before the graph runs, the local account list is refreshed from Supabase (the source of truth); if Supabase
can't be reached, the last local copy is used.
Publish sends the digest to Supabase, with each account's check for this run (account_checks); if that fails
it waits in a local outbox for the next run (publish.py).
New posts are written to memory only in `remember`, after publishing, so a crashed run loses nothing:
the posts are simply read again the next day.
"""

import logging
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import get_current_run_tree, traceable

from . import config, platforms
from .accounts import PostgresAccountStore
from .analyze import RECENT_STORY_DAYS, no_news_digest, triage_items, write_digest
from .dedupe import drop_cross_duplicates
from .memory import Memory, now_iso
from .publish import Outbox, Publisher, SupabasePublisher, publish_with_fallback
from .reader import ReadResult, read_account

log = logging.getLogger(__name__)

Reader = Callable[..., ReadResult]
Triager = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
Writer = Callable[[list[dict[str, Any]], list[dict[str, Any]], str], dict[str, Any]]
AccountsLoader = Callable[[], list[dict[str, Any]]]


class PipelineState(TypedDict, total=False):
    run_id: int
    digest_date: str
    trace_url: str | None
    limit: int
    accounts_source: str  # where the account list came from: supabase / local ...
    accounts: list[dict[str, Any]]  # rows from the accounts table
    reads: list[dict[str, Any]]  # {"account": row, "posts": [Post, ...]} for accounts read successfully
    account_stats: list[dict[str, Any]]
    errors: list[str]
    items: list[dict[str, Any]]  # new posts (dicts from Memory.filter_unseen), after triage with "relevance"
    relevant_items: int  # posts at or above the relevance threshold
    digest: dict[str, Any] | None
    published: bool
    published_to: str | None  # "supabase" or "outbox:<path>"
    publish_outcome: str | None  # inserted / extended / kept_existing, None when queued
    outbox_flushed: list[str]  # queued digests from earlier runs sent during this run
    publish_errors: list[str]


def build_graph(
    memory: Memory,
    *,
    reader: Reader = read_account,
    triager: Triager = triage_items,
    writer: Writer = write_digest,
    publisher: Publisher | None = None,
    outbox_dir: Path | None = None,
    min_relevance: int | None = None,
):
    """Compile the pipeline. `reader`, `triager`, `writer`, `publisher` and `outbox_dir` can be swapped in tests."""
    publisher = publisher or SupabasePublisher(config.SUPABASE_DB_URL)
    outbox = Outbox(outbox_dir or config.HARCERZ_OUTBOX_DIR)
    min_relevance = config.HARCERZ_MIN_RELEVANCE if min_relevance is None else min_relevance

    def select_accounts(state: PipelineState) -> PipelineState:
        accounts = memory.accounts_due(limit=state["limit"], platforms=list(platforms.names()))
        by_platform = ", ".join(f"{p} {sum(a['platform'] == p for a in accounts)}" for p in platforms.names()
                                if any(a["platform"] == p for a in accounts))
        log.info("selected %d account(s) (limit %d)%s", len(accounts), state["limit"], f": {by_platform}" if accounts else "")
        return {"accounts": accounts}

    def read_accounts(state: PipelineState) -> PipelineState:
        # One account at a time: the browser profile can only be open in one browser
        reads, stats, errors = [], [], []
        total = len(state["accounts"])
        for n, acc in enumerate(state["accounts"], 1):
            log.info("[%d/%d] reading %s (%s)", n, total, acc["name"] or acc["url"], acc["platform"])
            entry = {
                "account_id": acc["id"],
                "platform": acc["platform"],
                "url": acc["url"],
                "name": acc["name"],
                "checked_at": now_iso(),
            }
            try:
                result = reader(acc["url"], memory=memory, platform=acc["platform"])
            except Exception as e:  # one broken account must not stop the run
                log.exception("[%d/%d] reading %s failed", n, total, acc["url"])
                memory.mark_checked(acc["id"], ok=False)
                errors.append(f"{acc['url']}: {type(e).__name__}: {e}")
                stats.append({**entry, "status": "error"})
                continue
            if result.page.blocked:
                log.warning("[%d/%d] blocked: %s", n, total, result.page.blocked_reason)
                memory.mark_checked(acc["id"], ok=False)
                errors.append(f"{acc['url']}: blocked: {result.page.blocked_reason}")
                stats.append({**entry, "status": "blocked", **result.stats})
                continue
            log.info("[%d/%d] ok: %s", n, total, read_summary(result.stats))
            memory.mark_checked(acc["id"], ok=True)
            reads.append({"account": acc, "posts": result.page.posts})
            stats.append({**entry, "status": "ok", **result.stats})
        return {"reads": reads, "account_stats": stats, "errors": errors}

    def dedupe(state: PipelineState) -> PipelineState:
        items = []
        for r in state["reads"]:
            acc = r["account"]
            fresh = memory.filter_unseen(r["posts"], platform=acc["platform"], author=acc["name"] or acc["url"])
            items += [{**it, "account_url": acc["url"]} for it in fresh]
        unique = drop_cross_duplicates(items)
        read = sum(len(r["posts"]) for r in state["reads"])
        log.info("dedupe: %d post(s) read, %d new (%d duplicate across accounts)", read, len(unique), len(items) - len(unique))
        return {"items": unique}

    def triage(state: PipelineState) -> PipelineState:
        if not state["items"]:
            log.info("triage: nothing new, no model call")
            return {"items": []}
        items = triager(state["items"])
        relevant = sum((it.get("relevance") or 0) >= min_relevance for it in items)
        log.info("triage: %d of %d item(s) relevant (>= %d)", relevant, len(items), min_relevance)
        return {"items": items}

    def digest(state: PipelineState) -> PipelineState:
        relevant = [it for it in state["items"] if (it.get("relevance") or 0) >= min_relevance]
        relevant.sort(key=lambda it: it["relevance"], reverse=True)
        if relevant:
            # including today's: a later run extends the day's digest and must not repeat its stories
            tomorrow = (date.fromisoformat(state["digest_date"]) + timedelta(days=1)).isoformat()
            recent = memory.recent_stories(days=RECENT_STORY_DAYS, before=tomorrow)
            log.info("digest: writing from %d relevant item(s)...", len(relevant))
            result = writer(relevant, recent, state["digest_date"])
            log.info("digest: %d story(ies): %s", len(result.get("stories") or []), result.get("headline"))
        else:
            stats = state.get("account_stats", [])
            log.info("digest: no relevant items, a 'no news' digest without a model call")
            result = no_news_digest(
                state["digest_date"],
                accounts_selected=len(state.get("accounts", [])),
                accounts_ok=sum(s["status"] == "ok" for s in stats),
                new_items=len(state["items"]),
                min_relevance=min_relevance,
            )
        return {"digest": result, "relevant_items": len(relevant)}

    def publish(state: PipelineState) -> PipelineState:
        publication = {
            **state["digest"],
            "stats": digest_stats(state),
            "langsmith_trace_url": state.get("trace_url"),
            "account_checks": account_checks(state, min_relevance),
        }
        result = publish_with_fallback(publication, state["run_id"], publisher, outbox)
        log.info("publish: %s%s%s", result.published_to, f" ({result.outcome})" if result.outcome else "",
                 f"; outbox flushed: {', '.join(result.flushed)}" if result.flushed else "")
        # Queued counts as published: the digest will reach Supabase on a later run
        return {
            "published": True,
            "published_to": result.published_to,
            "publish_outcome": result.outcome,
            "outbox_flushed": result.flushed,
            "publish_errors": result.errors,
        }

    def remember(state: PipelineState) -> PipelineState:
        published = state.get("published", False)
        digest = state.get("digest") or {}
        in_digest = {it["item_key"] for it in digest.get("items", [])} if published else set()
        items = [
            {**it, "published_on": state["digest_date"]} if it["item_key"] in in_digest else it
            for it in state.get("items", [])
        ]
        memory.remember_items(items)  # relevant or not: never analysed again
        # accounts that relevant posts shared or mentioned: leads for discovery (review.py)
        leads = memory.remember_mentions(state["digest_date"], [it for it in items if (it.get("relevance") or 0) >= min_relevance])
        log.info("remember: %d item(s) marked as seen, %d lead(s) for discovery", len(items), leads)
        stories = digest.get("stories") or []
        if published and stories:
            memory.remember_stories(state["digest_date"], stories)
        memory.finish_run(state["run_id"], "ok", run_stats(state))
        return {}

    g = StateGraph(PipelineState)
    for node in (select_accounts, read_accounts, dedupe, triage, digest, publish, remember):
        g.add_node(node.__name__, node)
    g.add_edge(START, "select_accounts")
    g.add_edge("select_accounts", "read_accounts")
    g.add_edge("read_accounts", "dedupe")
    g.add_edge("dedupe", "triage")
    g.add_edge("triage", "digest")
    g.add_edge("digest", "publish")
    g.add_edge("publish", "remember")
    g.add_edge("remember", END)
    return g.compile()


def read_summary(stats: dict[str, Any]) -> str:
    """One line from a reader's stats, whatever the reader."""
    parts = [f"{stats.get('posts_extracted', 0)} post(s)"]
    if stats.get("posts_skipped_seen"):
        parts.append(f"{stats['posts_skipped_seen']} seen skipped")
    if stats.get("posts_skipped_old"):
        parts.append(f"{stats['posts_skipped_old']} old skipped")
    if "posts_on_page" in stats:
        parts.append(f"{stats['posts_on_page']} on page, {stats.get('scrolls', 0)} scroll(s)")
    if stats.get("feed_url"):
        parts.append(f"feed {stats['feed_url']}{'' if stats.get('feed_discovered') else ' (cached)'}")
    if stats.get("method") == "listing":
        parts.append(f"no feed: listing page {stats.get('listing_url')}, {stats.get('articles_found', 0)} article link(s)")
    if stats.get("articles_fetched"):
        parts.append(f"{stats['articles_fetched']} article(s) fetched")
    if stats.get("source"):
        parts.append(f"{stats['source']}: {stats.get('results', 0)} result(s)")
    if stats.get("preprints"):
        parts.append(f"{stats['preprints']} preprint(s)")
    parts.append("model called" if stats.get("model_called") else "no model call")
    return ", ".join(parts)


def account_checks(state: PipelineState, min_relevance: int) -> list[dict[str, Any]]:
    """One check per account read in this run, published to account_checks for the account review."""
    in_digest = {it["item_key"] for it in (state.get("digest") or {}).get("items", [])}
    checks = []
    for s in state.get("account_stats", []):
        own = [it for it in state.get("items", []) if it.get("account_url") == s["url"]]
        checks.append(
            {
                "platform": s["platform"],
                "account_url": s["url"],
                "checked_at": s["checked_at"],
                "status": s["status"],
                "new_posts": len(own),
                "relevant_posts": sum((it.get("relevance") or 0) >= min_relevance for it in own),
                "digest_items": sum(it["item_key"] in in_digest for it in own),
            }
        )
    return checks


def digest_stats(state: PipelineState) -> dict[str, Any]:
    """Stats stored with the digest in Supabase."""
    stats = state.get("account_stats", [])
    return {
        "run_id": state["run_id"],
        "accounts_source": state.get("accounts_source"),
        "accounts_selected": len(state.get("accounts", [])),
        "accounts_ok": sum(s["status"] == "ok" for s in stats),
        "accounts_failed": sum(s["status"] != "ok" for s in stats),
        "posts_extracted": sum(s.get("posts_extracted", 0) for s in stats),
        "new_items": len(state.get("items", [])),
        "relevant_items": state.get("relevant_items", 0),
        "errors": state.get("errors", []),
        "accounts": stats,
    }


def run_stats(state: PipelineState) -> dict[str, Any]:
    """Stats stored locally in the runs table (and printed by the CLI)."""
    stats = digest_stats(state)
    del stats["run_id"]
    return {
        **stats,
        "published": state.get("published", False),
        "published_to": state.get("published_to"),
        "publish_outcome": state.get("publish_outcome"),
        "outbox_flushed": state.get("outbox_flushed", []),
        "publish_errors": state.get("publish_errors", []),
    }


def _trace_url(run_tree) -> str | None:
    if run_tree is None:
        return None
    try:
        return run_tree.get_url()
    except Exception:  # tracing off or not reachable: the run works without a link
        return None


@traceable(name="sync_accounts", run_type="tool")
def sync_accounts(memory: Memory, loader: AccountsLoader | None) -> str:
    """Refresh the local account list from Supabase. Returns where today's account list comes from."""
    if loader is None:
        return "local"  # no Supabase configured (test mode): accounts come from config/accounts.yaml
    try:
        synced = memory.sync_accounts(loader())
    except Exception as e:  # Supabase down: the last local copy is good enough for today
        log.warning("account sync failed, using the local copy: %s", e)
        return "local (supabase unreachable)"
    if not synced:
        log.warning("no accounts in Supabase yet, using the local copy (run scripts/import_accounts.py)")
        return "local (no accounts in supabase)"
    return "supabase"


def default_accounts_loader() -> AccountsLoader | None:
    return PostgresAccountStore(config.SUPABASE_DB_URL).list_accounts if config.SUPABASE_DB_URL else None


@traceable(name="daily_run")
def run_daily(
    limit: int | None = None,
    *,
    memory_path: Path | None = None,
    reader: Reader = read_account,
    triager: Triager = triage_items,
    writer: Writer = write_digest,
    publisher: Publisher | None = None,
    outbox_dir: Path | None = None,
    today: date | None = None,
    accounts_loader: AccountsLoader | None = None,
) -> dict[str, Any]:
    """Run the whole pipeline once. Returns the run stats.
    `accounts_loader` returns the accounts from Supabase (default: from SUPABASE_DB_URL, if set)."""
    digest_date = (today or date.today()).isoformat()
    run_tree = get_current_run_tree()
    with Memory(memory_path or config.HARCERZ_MEMORY_DB) as memory:
        trace_url = _trace_url(run_tree)
        run_id = memory.start_run(trace_url)
        accounts_source = sync_accounts(memory, accounts_loader or default_accounts_loader())
        log.info("run %d for %s: accounts from %s%s", run_id, digest_date, accounts_source,
                 f", trace {trace_url}" if trace_url else "")
        if run_tree is not None:
            run_tree.add_metadata({"digest_date": digest_date, "run_id": run_id})
        graph = build_graph(
            memory, reader=reader, triager=triager, writer=writer, publisher=publisher, outbox_dir=outbox_dir
        )
        try:
            state = graph.invoke(
                {
                    "run_id": run_id,
                    "digest_date": digest_date,
                    "trace_url": trace_url,
                    "accounts_source": accounts_source,
                    "limit": limit or config.HARCERZ_MAX_ACCOUNTS,
                },
                config={"run_name": "daily_pipeline"},
            )
        except Exception as e:
            memory.finish_run(run_id, "failed", {"error": f"{type(e).__name__}: {e}"})
            raise
        log.info("run %d finished", run_id)
        return {"run_id": run_id, **run_stats(state)}
