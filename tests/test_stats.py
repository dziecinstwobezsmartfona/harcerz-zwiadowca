"""Account statistics and clean-up rules (stats.py): no agent dependencies, shared by the review and the API."""

import subprocess
import sys
from datetime import datetime

from harcerz_zwiadowca import review
from harcerz_zwiadowca.stats import ReviewSettings, account_performance, removal_reason

S = ReviewSettings(window_days=28, min_checks=3, min_reviewed=2, max_failures=3, max_candidates=5, min_relevance=8)


def acc(id):
    return {"id": id, "platform": "facebook", "url": f"https://facebook.com/acc-{id}", "name": f"Acc {id}", "status": "active"}


def check(account_id, day, status="ok", new=1, relevant=0, digest=0):
    return {"account_id": account_id, "checked_at": datetime(2026, 11, day, 8), "status": status,
            "new_posts": new, "relevant_posts": relevant, "digest_items": digest}


def perf(**kw):
    base = {"checks": 5, "ok_checks": 5, "failed_in_a_row": 0, "new_posts": 5, "relevant_posts": 2,
            "digest_items": 2, "selected": 1, "rejected": 0}
    return {**base, **kw}


def test_performance_counts_and_failure_streak():
    checks = [check(1, 20, relevant=1, digest=1), check(1, 22, "blocked", new=0), check(1, 21, "error", new=0),
              check(1, 23, new=2), check(1, 24, "error", new=0), check(99, 24)]
    reviewed = [{"account_id": 1, "review_status": "selected"}, {"account_id": 1, "review_status": "rejected"},
                {"account_id": None, "review_status": "selected"}]
    p = account_performance([acc(1)], checks, reviewed)[1]
    assert (p["checks"], p["ok_checks"], p["failed_in_a_row"]) == (5, 2, 1)
    assert (p["new_posts"], p["relevant_posts"], p["digest_items"], p["selected"], p["rejected"]) == (3, 1, 1, 1, 1)


def test_removal_reasons():
    assert removal_reason(perf(), S) is None
    assert removal_reason(perf(failed_in_a_row=3, ok_checks=0), S) == "failing"
    assert removal_reason(perf(ok_checks=2, new_posts=0), S) is None  # not enough successful checks yet
    assert removal_reason(perf(new_posts=0, relevant_posts=0), S) == "inactive"
    assert removal_reason(perf(relevant_posts=0), S) == "no_relevant_posts"
    assert removal_reason(perf(selected=0, rejected=2), S) == "not_selected"
    assert removal_reason(perf(selected=0, rejected=1), S) is None  # too few verdicts


def test_review_reexports_the_rules():
    assert review.ReviewSettings is ReviewSettings
    assert review.account_performance is account_performance
    assert review.removal_reason is removal_reason


def test_api_modules_import_no_agent_code():
    code = (
        "import sys, harcerz_zwiadowca.stats, harcerz_zwiadowca.accounts, harcerz_zwiadowca.platforms, harcerz_zwiadowca.api; "
        "heavy = [m for m in ('langgraph', 'langchain', 'langsmith', 'playwright', 'httpx') if m in sys.modules]; "
        "print(','.join(heavy))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "", f"agent modules imported: {out}"
