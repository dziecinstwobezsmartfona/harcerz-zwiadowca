"""The daily run as a LangGraph graph:

    select_accounts -> read_accounts -> dedupe -> triage -> digest -> publish -> remember
                                          \\__ (no new posts) ________________/

Triage, digest and publish are placeholders for now (steps 9 and 10): each later step replaces one node's body.
New posts are written to memory only in `remember`, after publishing, so a crashed run loses nothing:
the posts are simply read again the next day.
"""

import json
import logging
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import get_current_run_tree, traceable

from . import config
from .dedupe import drop_cross_duplicates
from .memory import Memory
from .reader import ReadResult, read_account

log = logging.getLogger(__name__)

SUPPORTED_PLATFORMS = ["facebook"]

Reader = Callable[..., ReadResult]


class PipelineState(TypedDict, total=False):
    run_id: int
    digest_date: str
    limit: int
    accounts: list[dict[str, Any]]  # rows from the accounts table
    reads: list[dict[str, Any]]  # {"account": row, "posts": [Post, ...]} for accounts read successfully
    account_stats: list[dict[str, Any]]
    errors: list[str]
    items: list[dict[str, Any]]  # new posts (dicts from Memory.filter_unseen), later with "relevance"
    digest: dict[str, Any] | None
    published: bool
    published_to: str | None


def build_graph(memory: Memory, *, reader: Reader = read_account, digest_dir: Path | None = None):
    """Compile the pipeline. `reader` and `digest_dir` can be swapped in tests."""
    digest_dir = digest_dir or config.HARCERZ_DIGEST_DIR

    def select_accounts(state: PipelineState) -> PipelineState:
        return {"accounts": memory.accounts_due(limit=state["limit"], platforms=SUPPORTED_PLATFORMS)}

    def read_accounts(state: PipelineState) -> PipelineState:
        # One account at a time: the browser profile can only be open in one browser
        reads, stats, errors = [], [], []
        for acc in state["accounts"]:
            entry = {"account_id": acc["id"], "url": acc["url"], "name": acc["name"]}
            try:
                result = reader(acc["url"], memory=memory, platform=acc["platform"])
            except Exception as e:  # one broken account must not stop the run
                log.exception("reading %s failed", acc["url"])
                memory.mark_checked(acc["id"], ok=False)
                errors.append(f"{acc['url']}: {type(e).__name__}: {e}")
                stats.append({**entry, "status": "error"})
                continue
            if result.page.blocked:
                memory.mark_checked(acc["id"], ok=False)
                errors.append(f"{acc['url']}: blocked: {result.page.blocked_reason}")
                stats.append({**entry, "status": "blocked", **result.stats})
                continue
            memory.mark_checked(acc["id"], ok=True)
            reads.append({"account": acc, "posts": result.page.posts})
            stats.append({**entry, "status": "ok", **result.stats})
        return {"reads": reads, "account_stats": stats, "errors": errors}

    def dedupe(state: PipelineState) -> PipelineState:
        items = []
        for r in state["reads"]:
            acc = r["account"]
            items += memory.filter_unseen(r["posts"], platform=acc["platform"], author=acc["name"] or acc["url"])
        return {"items": drop_cross_duplicates(items)}

    def has_new_items(state: PipelineState) -> str:
        return "triage" if state["items"] else "remember"

    def triage(state: PipelineState) -> PipelineState:
        # Placeholder (step 9): keep everything, relevance unknown
        return {"items": [{**it, "relevance": None} for it in state["items"]]}

    def digest(state: PipelineState) -> PipelineState:
        # Placeholder (step 9): a plain list of the new posts, no model call
        return {
            "digest": {
                "digest_date": state["digest_date"],
                "stories": [],
                "items": [
                    {k: it.get(k) for k in ("platform", "author", "url", "posted_at", "text", "relevance")}
                    for it in state["items"]
                ],
            }
        }

    def publish(state: PipelineState) -> PipelineState:
        # Placeholder (step 10): write a local JSON file instead of Supabase.
        # One file per run, so a second run on the same day doesn't overwrite the first.
        digest_dir.mkdir(parents=True, exist_ok=True)
        path = digest_dir / f"{state['digest_date']}_run{state['run_id']}.json"
        path.write_text(json.dumps(state["digest"], ensure_ascii=False, indent=2), encoding="utf-8")
        return {"published": True, "published_to": str(path)}

    def remember(state: PipelineState) -> PipelineState:
        published = state.get("published", False)
        items = state.get("items", [])
        if published:
            items = [{**it, "published_on": state["digest_date"]} for it in items]
        memory.remember_items(items)  # relevant or not: never analysed again
        stories = (state.get("digest") or {}).get("stories") or []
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
    g.add_conditional_edges("dedupe", has_new_items, ["triage", "remember"])
    g.add_edge("triage", "digest")
    g.add_edge("digest", "publish")
    g.add_edge("publish", "remember")
    g.add_edge("remember", END)
    return g.compile()


def run_stats(state: PipelineState) -> dict[str, Any]:
    stats = state.get("account_stats", [])
    return {
        "accounts_selected": len(state.get("accounts", [])),
        "accounts_ok": sum(s["status"] == "ok" for s in stats),
        "accounts_failed": sum(s["status"] != "ok" for s in stats),
        "posts_extracted": sum(s.get("posts_extracted", 0) for s in stats),
        "new_items": len(state.get("items", [])),
        "published": state.get("published", False),
        "published_to": state.get("published_to"),
        "errors": state.get("errors", []),
        "accounts": stats,
    }


def _trace_url(run_tree) -> str | None:
    if run_tree is None:
        return None
    try:
        return run_tree.get_url()
    except Exception:  # tracing off or not reachable: the run works without a link
        return None


@traceable(name="daily_run")
def run_daily(
    limit: int | None = None,
    *,
    memory_path: Path | None = None,
    reader: Reader = read_account,
    digest_dir: Path | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Run the whole pipeline once. Returns the run stats."""
    digest_date = (today or date.today()).isoformat()
    run_tree = get_current_run_tree()
    with Memory(memory_path or config.HARCERZ_MEMORY_DB) as memory:
        run_id = memory.start_run(_trace_url(run_tree))
        if run_tree is not None:
            run_tree.add_metadata({"digest_date": digest_date, "run_id": run_id})
        graph = build_graph(memory, reader=reader, digest_dir=digest_dir)
        try:
            state = graph.invoke(
                {"run_id": run_id, "digest_date": digest_date, "limit": limit or config.HARCERZ_MAX_ACCOUNTS},
                config={"run_name": "daily_pipeline"},
            )
        except Exception as e:
            memory.finish_run(run_id, "failed", {"error": f"{type(e).__name__}: {e}"})
            raise
        return {"run_id": run_id, **run_stats(state)}
