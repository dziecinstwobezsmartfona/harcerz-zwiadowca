"""Account statistics and the clean-up rules, without any agent dependencies (no LangGraph, LangChain or browser).

Used by the account review (review.py) and by the API, so both judge accounts the same way.
"""

from dataclasses import dataclass, field
from typing import Any

from . import config


@dataclass
class ReviewSettings:
    window_days: int = field(default_factory=lambda: config.HARCERZ_REVIEW_WINDOW_DAYS)
    min_checks: int = field(default_factory=lambda: config.HARCERZ_REVIEW_MIN_CHECKS)  # successful checks
    min_reviewed: int = 3  # reader verdicts needed before "never selected" counts
    max_failures: int = 5  # failed checks in a row that make an account "failing"
    max_candidates: int = field(default_factory=lambda: config.HARCERZ_DISCOVERY_MAX_CANDIDATES)  # browser visits
    max_web_candidates: int = field(default_factory=lambda: config.HARCERZ_DISCOVERY_MAX_WEB_CANDIDATES)
    min_relevance: int = field(default_factory=lambda: config.HARCERZ_MIN_RELEVANCE)
    recheck_days: int = 90  # a screened-out account can be checked again after this many days

    def budget(self, platform: str) -> int:
        """Candidates checked per review for a platform: websites need no browser, so they have their own budget."""
        return self.max_web_candidates if platform == "web" else self.max_candidates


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
