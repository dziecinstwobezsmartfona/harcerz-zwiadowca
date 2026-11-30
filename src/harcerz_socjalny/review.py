"""Account review: propose accounts to remove and discover new ones. Run it on any schedule:

    uv run harcerz-socjalny --review-accounts [--no-cleanup] [--no-discovery] [--max-candidates N] [--dry-run]

A LangGraph graph:  load -> cleanup -> gather_candidates -> check_candidates -> save

Clean-up uses rules on the last HARCERZ_REVIEW_WINDOW_DAYS of account checks and readers' verdicts (no model).
Discovery is described in discovery.py. Everything ends up as proposals in Supabase: a human decides.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import traceable

from . import config
from .accounts import PostgresAccountStore
from .analyze import load_focus, triage_items
from .dedupe import account_key
from .discovery import (
    Search,
    SerperSearch,
    check_candidate,
    rank_candidates,
    search_accounts,
    selected_keys,
    write_search_queries,
)
from .memory import Memory
from .reader import read_account

log = logging.getLogger(__name__)

QueryWriter = Callable[[list[str], list[str]], list[str]]  # (known account names, recent story titles) -> queries


@dataclass
class ReviewSettings:
    window_days: int = field(default_factory=lambda: config.HARCERZ_REVIEW_WINDOW_DAYS)
    min_checks: int = field(default_factory=lambda: config.HARCERZ_REVIEW_MIN_CHECKS)  # successful checks
    min_reviewed: int = 3  # reader verdicts needed before "never selected" counts
    max_failures: int = 5  # failed checks in a row that make an account "failing"
    max_candidates: int = field(default_factory=lambda: config.HARCERZ_DISCOVERY_MAX_CANDIDATES)
    min_relevance: int = field(default_factory=lambda: config.HARCERZ_MIN_RELEVANCE)
    recheck_days: int = 90  # a screened-out account can be checked again after this many days


# ---------------------------------------------------------------- clean-up rules


def account_performance(
    accounts: list[dict[str, Any]], checks: list[dict[str, Any]], reviewed: list[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    """Per account: checks, successful checks, failed checks in a row (latest first), new / relevant / digest
    posts, and how many digest items readers selected and rejected."""
    perf = {
        a["id"]: {"checks": 0, "ok_checks": 0, "failed_in_a_row": 0, "new_posts": 0, "relevant_posts": 0,
                  "digest_items": 0, "selected": 0, "rejected": 0, "last_checked_at": None}
        for a in accounts
    }
    for c in sorted(checks, key=lambda c: str(c["checked_at"])):
        p = perf.get(c["account_id"])
        if p is None:
            continue
        p["checks"] += 1
        if c["status"] == "ok":
            p["ok_checks"] += 1
            p["failed_in_a_row"] = 0
        else:
            p["failed_in_a_row"] += 1
        for k in ("new_posts", "relevant_posts", "digest_items"):
            p[k] += c.get(k) or 0
        p["last_checked_at"] = str(c["checked_at"])
    for r in reviewed:
        p = perf.get(r.get("account_id"))
        if p is not None and r["review_status"] in ("selected", "rejected"):
            p[r["review_status"]] += 1
    return perf


def removal_reason(p: dict[str, Any], s: ReviewSettings) -> str | None:
    """Why an active account should go, or None. Content rules need enough successful checks."""
    if p["failed_in_a_row"] >= s.max_failures:
        return "failing"
    if p["ok_checks"] < s.min_checks:
        return None
    if p["new_posts"] == 0:
        return "inactive"
    if p["relevant_posts"] == 0:
        return "no_relevant_posts"
    if p["selected"] + p["rejected"] >= s.min_reviewed and p["selected"] == 0:
        return "not_selected"
    return None


def removal_proposals(
    accounts: list[dict[str, Any]],
    perf: dict[int, dict[str, Any]],
    proposals: list[dict[str, Any]],
    s: ReviewSettings,
    today: date,
) -> list[dict[str, Any]]:
    """Removal proposals for active accounts. Skipped: accounts with a pending removal proposal, or one a human
    dismissed within the window. If most accounts are failing, the problem is the agent (e.g. logged out of
    Facebook), not the accounts, so nobody is proposed for failing."""
    since = today - timedelta(days=s.window_days)
    snoozed = {
        p["account_id"]
        for p in proposals
        if p["kind"] == "remove"
        and (p["status"] == "pending" or (p["status"] == "dismissed" and _day(p.get("decided_at")) >= since))
    }
    active = [a for a in accounts if a["status"] == "active"]
    failing = [a for a in active if perf[a["id"]]["failed_in_a_row"] >= s.max_failures]
    agent_problem = len(failing) > len(active) / 2

    result = []
    for a in active:
        if a["id"] in snoozed:
            continue
        reason = removal_reason(perf[a["id"]], s)
        if reason is None or (reason == "failing" and agent_problem):
            continue
        evidence = {**perf[a["id"]], "window_days": s.window_days, "since": since.isoformat()}
        result.append({"account_id": a["id"], "url": a["url"], "name": a.get("name"), "reason": reason,
                       "evidence": evidence})
    return result


def known_accounts(accounts: list[dict[str, Any]], s: ReviewSettings, today: date) -> set[str]:
    """Accounts discovery must not propose: all of them, except screened-out ones due for another check."""
    recheck_before = today - timedelta(days=s.recheck_days)
    known = set()
    for a in accounts:
        if a["status"] == "screened_out":
            checked_on = (a.get("discovery") or {}).get("checked_on")
            if checked_on and date.fromisoformat(checked_on) < recheck_before:
                continue
        known.add(account_key(a["url"]))
    return known


def _day(value: Any) -> date:
    if value is None:
        return date.min
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


# ---------------------------------------------------------------- the graph


class ReviewState(TypedDict, total=False):
    today: str
    cleanup: bool
    discovery: bool
    dry_run: bool
    accounts: list[dict[str, Any]]
    perf: dict[int, dict[str, Any]]
    proposals: list[dict[str, Any]]
    reviewed: list[dict[str, Any]]
    removals: list[dict[str, Any]]
    queries: list[str]
    candidates: list[dict[str, Any]]  # ranked leads to check
    checked: list[dict[str, Any]]  # candidates with their "check"
    saved: dict[str, int]
    errors: list[str]


def build_review_graph(
    store,
    memory: Memory,
    *,
    reader=read_account,
    triager=triage_items,
    search: Search | None = None,
    query_writer: QueryWriter | None = None,
    settings: ReviewSettings | None = None,
):
    s = settings or ReviewSettings()

    def load(state: ReviewState) -> ReviewState:
        since = date.fromisoformat(state["today"]) - timedelta(days=s.window_days)
        accounts = store.list_accounts()
        reviewed = store.reviewed_items_since(since)
        perf = account_performance(accounts, store.checks_since(since), reviewed)
        return {"accounts": accounts, "perf": perf, "proposals": store.proposals(), "reviewed": reviewed}

    def cleanup(state: ReviewState) -> ReviewState:
        if not state["cleanup"]:
            return {"removals": []}
        today = date.fromisoformat(state["today"])
        return {"removals": removal_proposals(state["accounts"], state["perf"], state["proposals"], s, today)}

    def gather_candidates(state: ReviewState) -> ReviewState:
        if not state["discovery"]:
            return {"candidates": [], "queries": []}
        today = date.fromisoformat(state["today"])
        since = today - timedelta(days=s.window_days)
        errors: list[str] = []
        queries: list[str] = []
        hits: list[dict[str, Any]] = []
        if search is not None and query_writer is not None:
            names = [a["name"] or a["url"] for a in state["accounts"] if a["status"] in ("active", "paused")]
            titles = [st["title"] for st in memory.recent_stories(days=s.window_days, before=today + timedelta(days=1))]
            try:
                queries = query_writer(names, titles)
            except Exception as e:  # without queries, the snowball leads still work
                log.exception("writing search queries failed")
                errors.append(f"search queries: {type(e).__name__}: {e}")
            hits, search_errors = search_accounts(queries, search)
            errors += search_errors
        candidates = rank_candidates(
            memory.recent_mentions(since),
            selected_keys(state["reviewed"]),
            hits,
            known_accounts(state["accounts"], s, today),
            s.max_candidates,
        )
        return {"candidates": candidates, "queries": queries, "errors": state.get("errors", []) + errors}

    def check_candidates(state: ReviewState) -> ReviewState:
        # One at a time: the browser profile can only be open in one browser
        checked, errors = [], []
        for c in state["candidates"]:
            try:
                check = check_candidate(c, reader=reader, triager=triager, min_relevance=s.min_relevance)
            except Exception as e:  # one broken page must not stop the review
                log.exception("checking %s failed", c["url"])
                errors.append(f"{c['url']}: {type(e).__name__}: {e}")
                check = {"verdict": "unreachable", "reason": f"{type(e).__name__}: {e}"}
            checked.append({**c, "check": check})
        return {"checked": checked, "errors": state.get("errors", []) + errors}

    def save(state: ReviewState) -> ReviewState:
        found = {"candidate": [], "screened_out": []}
        for c in state["checked"]:
            verdict = c["check"]["verdict"]
            if verdict in found:  # unreachable pages are simply tried again next time
                found[verdict].append({"platform": c["platform"], "url": c["url"], "name": c["name"],
                                       "discovery": discovery_record(c, state["today"])})
        if state["dry_run"]:
            return {"saved": {}}
        return {"saved": store.save_review(state["removals"], found["candidate"], found["screened_out"])}

    g = StateGraph(ReviewState)
    for node in (load, cleanup, gather_candidates, check_candidates, save):
        g.add_node(node.__name__, node)
    g.add_edge(START, "load")
    g.add_edge("load", "cleanup")
    g.add_edge("cleanup", "gather_candidates")
    g.add_edge("gather_candidates", "check_candidates")
    g.add_edge("check_candidates", "save")
    g.add_edge("save", END)
    return g.compile()


def discovery_record(c: dict[str, Any], today: str) -> dict[str, Any]:
    """What accounts.discovery and the 'add' proposal's evidence store about a discovered account."""
    return {
        "checked_on": today,
        "score": c["score"],
        "found_via": {
            "mentions": c["mentions"],
            "selected_mentions": c["selected_mentions"],
            "mentioned_in": c["mentioned_in"],
            "search_queries": c["search_queries"],
        },
        "check": c["check"],
    }


def review_stats(state: ReviewState) -> dict[str, Any]:
    return {
        "today": state["today"],
        "dry_run": state["dry_run"],
        "removals": [{k: r[k] for k in ("account_id", "url", "name", "reason")} for r in state.get("removals", [])],
        "search_queries": state.get("queries", []),
        "candidates": [
            {"url": c["url"], "name": c["name"], "score": c["score"], "verdict": c["check"]["verdict"],
             "posts": c["check"].get("posts"), "relevant_posts": c["check"].get("relevant_posts")}
            for c in state.get("checked", [])
        ],
        "saved": state.get("saved", {}),
        "errors": state.get("errors", []),
    }


def default_query_writer(names: list[str], titles: list[str]) -> list[str]:
    return write_search_queries(names, titles, focus=load_focus())


@traceable(name="account_review")
def run_review(
    *,
    cleanup: bool = True,
    discovery: bool = True,
    dry_run: bool = False,
    max_candidates: int | None = None,
    store=None,
    memory_path: Path | None = None,
    reader=read_account,
    triager=triage_items,
    search: Search | None = None,
    query_writer: QueryWriter | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Run the account review once. Needs Supabase (SUPABASE_DB_URL). Returns what it proposed.
    Web search runs only with SERPER_API_KEY (or an injected `search`); otherwise discovery uses the snowball leads."""
    store = store or PostgresAccountStore(config.SUPABASE_DB_URL)
    if search is None and config.SERPER_API_KEY:
        search = SerperSearch(config.SERPER_API_KEY)
    if search is not None and query_writer is None:
        query_writer = default_query_writer
    if discovery and search is None:
        log.warning("SERPER_API_KEY is not set: discovery uses only accounts mentioned in relevant posts")
    settings = ReviewSettings()
    if max_candidates is not None:
        settings.max_candidates = max_candidates
    with Memory(memory_path or config.HARCERZ_MEMORY_DB) as memory:
        graph = build_review_graph(
            store, memory, reader=reader, triager=triager, search=search, query_writer=query_writer, settings=settings
        )
        state = graph.invoke(
            {"today": (today or date.today()).isoformat(), "cleanup": cleanup, "discovery": discovery,
             "dry_run": dry_run, "errors": []},
            config={"run_name": "account_review_graph"},
        )
    return review_stats(state)
