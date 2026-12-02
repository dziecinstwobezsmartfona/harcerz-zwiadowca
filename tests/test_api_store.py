"""API store logic that needs no database: story grouping, pagination, account stats, the pool path and the
input checks that run before any SQL. The SQL itself is checked against Supabase by scripts/try_api.py."""

from contextlib import contextmanager
from datetime import date, datetime

import pytest

from harcerz_zwiadowca.accounts import DECISIONS, PostgresAccountStore, proposal_outcome
from harcerz_zwiadowca.api_store import Page, PostgresApiStore, _page, group_items_by_story

UNUSED_DB = "postgresql://unused"  # these tests must fail before connecting if they try


def item(id, story, relevance=8):
    return {"id": id, "story_title": story, "relevance": relevance}


def test_group_items_follows_story_order_and_collects_orphans():
    stories = [{"title": "B", "summary": "b", "urls": ["x"]}, {"title": "A", "summary": "a"}, {"title": "Empty"}]
    items = [item(1, "A", 8), item(2, "B", 9), item(3, "A", 10), item(4, "Gone"), item(5, None)]
    groups = group_items_by_story(stories, items)
    assert [g["title"] for g in groups] == ["B", "A", "Empty", None]
    assert [it["id"] for it in groups[1]["items"]] == [3, 1]  # most relevant first
    assert groups[2]["items"] == []
    assert [it["id"] for it in groups[3]["items"]] == [4, 5]
    assert "urls" not in groups[0] and groups[0]["summary"] == "b"


def test_group_items_without_stories():
    assert group_items_by_story([], []) == []
    assert group_items_by_story(None, [item(1, "A")])[0]["title"] is None


def test_page_uses_the_extra_row_only_to_detect_more():
    rows = [{"id": i} for i in range(3)]
    assert _page(rows, 3, lambda r: r["id"]) == Page(rows)
    assert _page(rows, 2, lambda r: r["id"]) == Page(rows[:2], 1)


def test_proposal_outcome_comes_from_decisions():
    for kind in ("add", "remove"):
        assert proposal_outcome(kind) == {"accept": DECISIONS[(kind, True)], "dismiss": DECISIONS[(kind, False)]}


def test_input_checks_run_before_any_sql():
    store = PostgresAccountStore(UNUSED_DB)
    with pytest.raises(ValueError, match="platform"):
        store.add_account("instagram", "https://instagram.com/x")
    with pytest.raises(ValueError, match="not a facebook account"):
        store.add_account("facebook", "https://www.facebook.com/groups/123")
    with pytest.raises(ValueError, match="by hand"):
        store.update_account(1, status="candidate")
    with pytest.raises(ValueError, match="review status"):
        store.set_review_status([1], "approved")
    assert store.set_review_status([], "selected") == []
    with pytest.raises(ValueError):
        PostgresAccountStore(None)


class FakeCursor:
    def __init__(self, log):
        self.log = log

    def execute(self, sql, args=None):
        self.log.append(sql)

    def fetchall(self):
        return [{"id": 1}]


class FakePool:
    def __init__(self):
        self.log = []
        self.connections = 0

    @contextmanager
    def connection(self):
        self.connections += 1
        pool = self

        class Conn:
            @contextmanager
            def cursor(self, row_factory=None):
                yield FakeCursor(pool.log)

        yield Conn()


def test_store_uses_the_pool_when_given():
    pool = FakePool()
    store = PostgresAccountStore(None, pool=pool)
    assert store.set_review_status([1], "selected") == [1]
    assert pool.connections == 1 and "UPDATE digest_items" in pool.log[0]


class StatsStore(PostgresApiStore):
    """with_performance() with its three queries replaced."""

    def __init__(self, checks, reviewed, pending):
        super().__init__(UNUSED_DB)
        self.checks, self.reviewed, self.pending = checks, reviewed, pending

    def checks_since(self, since, account_ids=None):
        return [c for c in self.checks if c["account_id"] in account_ids]

    def reviewed_items_since(self, since, account_ids=None):
        return self.reviewed

    def pending_proposals_for(self, account_ids):
        return self.pending


def check(account_id, day, status="ok", new=1, relevant=0):
    return {"account_id": account_id, "checked_at": datetime(2026, 11, day, 8), "status": status,
            "new_posts": new, "relevant_posts": relevant, "digest_items": 0}


def test_with_performance_adds_stats_risk_and_pending_proposal(monkeypatch):
    monkeypatch.setattr("harcerz_zwiadowca.config.HARCERZ_REVIEW_MIN_CHECKS", 3)
    accounts = [{"id": 1, "status": "active"}, {"id": 2, "status": "paused"}, {"id": 3, "status": "active"}]
    checks = [check(1, d) for d in (20, 21, 22)] + [check(2, d) for d in (20, 21)] + [check(2, 22, "blocked", new=0)]
    store = StatsStore(checks, [{"account_id": 1, "review_status": "rejected"}], {2: {"id": 9, "kind": "remove"}})
    result = {a["id"]: a for a in store.with_performance(accounts, today=date(2026, 11, 30))}

    assert result[1]["performance"]["checks"] == 3 and result[1]["performance"]["rejected"] == 1
    assert result[1]["performance"]["ok_rate"] == 1.0
    assert result[1]["at_risk_reason"] == "no_relevant_posts"
    assert result[2]["performance"]["ok_rate"] == 0.667
    assert result[2]["at_risk_reason"] is None  # only active accounts are judged
    assert result[2]["pending_proposal"] == {"id": 9, "kind": "remove"}
    assert result[3]["performance"]["ok_rate"] is None and result[3]["pending_proposal"] is None
    assert store.with_performance([]) == []
