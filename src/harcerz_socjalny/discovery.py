"""Discovery of new accounts, in three steps:

1. leads: accounts that relevant posts shared or mentioned (remembered by the daily run, "snowball"),
   plus web search (Serper, Google results limited to the platform's site) with queries the model writes from
   the foundation's focus. Facebook's own search and recommendations are not used: scraping them puts
   the agent's login at risk, and their results are personalized and noisy.
2. ranking: known accounts are dropped; mentions in posts a reader selected count most.
3. checking: the top candidates are read like any account and their posts triaged. Only candidates
   with relevant posts are proposed; a human approves them.
"""

import logging
from collections.abc import Callable
from typing import Any

import httpx
from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage
from langsmith import traceable
from pydantic import BaseModel, Field

from . import config, platforms
from .analyze import excerpt
from .dedupe import account_key, normalize_url

log = logging.getLogger(__name__)

Search = Callable[[str], list[dict[str, Any]]]  # query -> [{"title", "link", "snippet"}, ...]

# Ranking weights: a mention in a post a reader selected is the strongest sign
SELECTED_MENTION_WEIGHT = 3
MENTION_WEIGHT = 2
SEARCH_QUERY_WEIGHT = 1
MAX_EXAMPLES = 5

# ---------------------------------------------------------------- web search


class SerperSearch:
    """Google results from serper.dev. Polish results first (gl/hl=pl)."""

    URL = "https://google.serper.dev/search"

    def __init__(self, api_key: str, *, gl: str = "pl", hl: str = "pl", num: int = 10, timeout: float = 20):
        self.api_key = api_key
        self.params = {"gl": gl, "hl": hl, "num": num}
        self.timeout = timeout

    @traceable(name="serper_search", run_type="tool")
    def __call__(self, query: str) -> list[dict[str, Any]]:
        response = httpx.post(
            self.URL,
            headers={"X-API-KEY": self.api_key, "Content-Type": "application/json"},
            json={"q": query, **self.params},
            timeout=self.timeout,
        )
        response.raise_for_status()
        return parse_serper(response.json())


def parse_serper(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"title": r.get("title"), "link": r["link"], "snippet": r.get("snippet")}
        for r in data.get("organic") or []
        if r.get("link")
    ]


def clean_title(title: str | None, platform: str = "facebook") -> str | None:
    """'Fundacja X | Facebook' -> 'Fundacja X'. A title that is only the platform's name gives None."""
    title = (title or "").strip()
    for suffix in platforms.get(platform).title_suffixes:
        title = title.removesuffix(suffix)
    title = title.strip()
    if not title or title.lower() == platform:
        return None
    return title


@traceable(name="search_accounts")
def search_accounts(
    queries: list[str], search: Search, platform: str = "facebook"
) -> tuple[list[dict[str, Any]], list[str]]:
    """Run each query limited to the platform's site and keep results that point to an account
    (a post link gives its account). Returns (hits, errors)."""
    site = platforms.get(platform)
    hits, errors = [], []
    for query in queries:
        try:
            results = search(f"{query} {site.search_filter}" if site.search_filter else query)
        except Exception as e:  # one failed query must not stop the review
            log.warning("search failed for %r: %s", query, e)
            errors.append(f"search {query!r}: {type(e).__name__}: {e}")
            continue
        for r in results:
            url = site.account_url(r.get("link"))
            if url:
                hits.append({"query": query, "platform": platform, "url": url, "name": clean_title(r.get("title"), platform)})
    return hits, errors


# ---------------------------------------------------------------- search queries

QUERY_PROMPT = """You help a Polish foundation find new social media accounts worth following.
Below is what the foundation cares about.

<focus>
{focus}
</focus>

Accounts it already follows:
{known}

Recent stories in its digests:
{recent}

Write {n} Google search queries that find Facebook pages of organizations, researchers, experts, journalists,
schools, parent initiatives and public institutions that regularly post about these topics: in Poland first,
then abroad. Mix Polish and English queries. Each query is a few keywords: no site: operator, no long phrases
in quotes. Look for accounts that are not on the list above."""


class SearchQueries(BaseModel):
    queries: list[str] = Field(description="Google search queries, a few keywords each")


def write_search_queries(
    known_names: list[str], recent_titles: list[str], *, focus: str, model=None, n: int = 6
) -> list[str]:
    model = model or init_chat_model(config.LARGE_MODEL)
    writer = model.with_structured_output(SearchQueries).with_config(run_name="write_search_queries")
    system = QUERY_PROMPT.format(
        focus=focus,
        known="\n".join(f"- {name}" for name in known_names) or "(none)",
        recent="\n".join(f"- {t}" for t in recent_titles) or "(none)",
        n=n,
    )
    result = writer.invoke([SystemMessage(content=system), HumanMessage(content=f"Write {n} queries.")])
    queries = dict.fromkeys(q.strip() for q in result.queries)
    return [q for q in queries if q][:n]


# ---------------------------------------------------------------- ranking


def rank_candidates(
    mentions: list[dict[str, Any]],
    selected_item_keys: set[str],
    hits: list[dict[str, Any]],
    known: set[str],
    limit: int,
) -> list[dict[str, Any]]:
    """Merge the leads per account, drop known accounts (`known` holds account_key values), best first."""
    by_key: dict[str, dict[str, Any]] = {}

    def lead(platform: str, url: str, name: str | None) -> dict[str, Any] | None:
        key = account_key(url)
        if key in known:
            return None
        c = by_key.setdefault(
            key,
            {"platform": platform, "url": url, "name": None, "mentions": 0, "selected_mentions": 0,
             "search_queries": [], "mentioned_in": []},
        )
        c["name"] = c["name"] or name
        return c

    for m in mentions:
        c = lead(m["platform"], m["account_url"], m.get("name"))
        if c is None:
            continue
        c["mentions"] += 1
        c["selected_mentions"] += m["item_key"] in selected_item_keys
        if len(c["mentioned_in"]) < MAX_EXAMPLES:
            c["mentioned_in"].append(m["item_key"])
    for h in hits:
        c = lead(h["platform"], h["url"], h.get("name"))
        if c is not None and h["query"] not in c["search_queries"]:
            c["search_queries"].append(h["query"])

    for c in by_key.values():
        c["score"] = (
            SELECTED_MENTION_WEIGHT * c["selected_mentions"]
            + MENTION_WEIGHT * c["mentions"]
            + SEARCH_QUERY_WEIGHT * len(c["search_queries"])
        )
    ranked = sorted(by_key.values(), key=lambda c: (-c["score"], c["name"] or c["url"]))
    return ranked[:limit]


def selected_keys(reviewed_items: list[dict[str, Any]]) -> set[str]:
    """item_key values (normalized URLs) of digest items a reader selected."""
    return {normalize_url(r["url"]) for r in reviewed_items if r.get("review_status") == "selected" and r.get("url")}


# ---------------------------------------------------------------- checking


@traceable(name="check_candidate")
def check_candidate(candidate: dict[str, Any], *, reader, triager, min_relevance: int) -> dict[str, Any]:
    """Read the candidate's recent posts and triage them like the daily run does.
    verdict: 'candidate' (has relevant posts), 'screened_out' (none) or 'unreachable' (blocked page)."""
    result = reader(candidate["url"], memory=None, platform=candidate["platform"])
    if result.page.blocked:
        return {"verdict": "unreachable", "reason": result.page.blocked_reason}
    author = candidate.get("name") or candidate["url"]
    items = [
        {**post.model_dump(), "item_key": normalize_url(post.url) or f"post:{n}", "author": author,
         "platform": candidate["platform"]}
        for n, post in enumerate(result.page.posts, 1)
    ]
    scored = triager(items) if items else []
    relevant = [it for it in scored if (it.get("relevance") or 0) >= min_relevance]
    best = sorted(scored, key=lambda it: it.get("relevance") or 0, reverse=True)[:3]
    dates = [it["posted_at"] for it in scored if it.get("posted_at")]
    return {
        "verdict": "candidate" if relevant else "screened_out",
        "posts": len(scored),
        "relevant_posts": len(relevant),
        "max_relevance": max((it.get("relevance") or 0 for it in scored), default=0),
        "latest_post": max(dates) if dates else None,
        "examples": [
            {"url": it.get("url"), "relevance": it.get("relevance"), "reason": it.get("relevance_reason"),
             "excerpt": excerpt(it.get("text"), 200)}
            for it in best
        ],
    }
