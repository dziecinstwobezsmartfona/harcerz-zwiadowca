"""HTTP API tests: FastAPI TestClient with an in-memory store (no database, no network)."""

from datetime import UTC, date, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient

from harcerz_zwiadowca import config, platforms
from harcerz_zwiadowca.accounts import DECISIONS, PendingProposalError
from harcerz_zwiadowca.api import Client, create_app, decode_cursor, encode_cursor, parse_tokens
from harcerz_zwiadowca.api_store import _page

RW, RO = "rw-token-0123456789abcdef", "ro-token-0123456789abcdef"
TOKENS = {RW: Client("dbs-strona", "rw"), RO: Client("articles-agent", "ro")}
NOW = datetime(2026, 11, 30, 8, tzinfo=UTC)


def item(id, digest_id=1, story="A", status="pending", relevance=9, account_id=1):
    return {"id": id, "digest_id": digest_id, "digest_date": date(2026, 11, 30), "account_id": account_id,
            "account_name": "Fundacja", "platform": "facebook", "author": "Fundacja", "url": f"https://facebook.com/p/{id}",
            "posted_at": NOW, "excerpt": "Fragment", "category": "research", "relevance": relevance, "story_title": story,
            "review_status": status, "reviewed_at": NOW if status != "pending" else None}


def perf(**kw):
    return {"checks": 4, "ok_checks": 3, "ok_rate": 0.75, "failed_in_a_row": 1, "new_posts": 5, "relevant_posts": 2,
            "digest_items": 2, "selected": 1, "rejected": 0, "last_checked_at": "2026-11-29 08:00:00+00:00", **kw}


def account(id, status="active", **kw):
    return {"id": id, "platform": "facebook", "url": f"https://facebook.com/acc-{id}", "name": f"Konto {id}", "note": None,
            "status": status, "source": "manual", "discovery": None, "added_at": NOW, "status_changed_at": NOW,
            "performance": perf(), "at_risk_reason": None, "pending_proposal": None, **kw}


def proposal_row(id, kind="remove", account_id=1):
    return {"id": id, "kind": kind, "reason": "inactive" if kind == "remove" else "discovered", "evidence": {"checks": 7},
            "status": "pending", "created_at": NOW, "decided_at": None, "account_id": account_id,
            "account_platform": "facebook", "account_url": f"https://facebook.com/acc-{account_id}",
            "account_name": f"Konto {account_id}", "account_status": "active" if kind == "remove" else "candidate"}


class FakeApiStore:
    def __init__(self):
        self.digests = {
            1: {"id": 1, "digest_date": date(2026, 11, 30), "headline": "Nagłówek", "summary": "Podsumowanie",
                "stories": [{"title": "B", "summary": "b", "category": "policy_law", "is_follow_up": True, "urls": []},
                            {"title": "A", "summary": "a", "category": "research", "is_follow_up": False, "urls": []}],
                "ideas": [{"title": "Pomysł", "format": "post", "angle": "Kąt"}], "stats": {"accounts_checked": 3},
                "langsmith_trace_url": "https://smith.example/r/1", "created_at": NOW, "updated_at": NOW},
            2: {"id": 2, "digest_date": date(2026, 11, 29), "headline": "Wczoraj", "summary": None, "stories": [],
                "ideas": [], "stats": {}, "langsmith_trace_url": None, "created_at": NOW, "updated_at": NOW},
        }
        self.items = [item(1, story="A", relevance=8), item(2, story="B", status="selected"), item(3, story="A", relevance=10),
                      item(4, story="Old"), item(5, digest_id=2, status="rejected")]
        self.accounts = [account(1), account(2, "paused", pending_proposal={"id": 7, "kind": "remove"}), account(3)]
        self.proposals = [proposal_row(7, "remove", 2), proposal_row(8, "add", 3)]
        self.calls = []

    def summary(self):
        return {"pending_items": 3, "review_window_days": 28, "pending_since": date(2026, 11, 2),
                "pending_proposals": {"add": 1, "remove": 1},
                "latest_digest": {k: self.digests[1][k] for k in ("id", "digest_date", "headline", "langsmith_trace_url")}}

    def list_digests(self, limit=50, before=None):
        self.calls.append(("list_digests", limit, before))
        rows = []
        for d in sorted(self.digests.values(), key=lambda d: d["digest_date"], reverse=True):
            if before is None or d["digest_date"] < before:
                counts = {s: sum(1 for i in self.items if i["digest_id"] == d["id"] and i["review_status"] == s)
                          for s in ("pending", "selected", "rejected")}
                rows.append({k: d[k] for k in ("id", "digest_date", "headline", "stats", "langsmith_trace_url")} | counts)
        return _page(rows[: limit + 1], limit, lambda r: r["digest_date"])

    def get_digest(self, digest_id=None, digest_date=None):
        d = next((d for d in self.digests.values() if d["id"] == digest_id or d["digest_date"] == digest_date), None)
        return None if d is None else {**d, "items": [i for i in self.items if i["digest_id"] == d["id"]]}

    def list_items(self, **filters):
        self.calls.append(("list_items", filters))
        rows = sorted(self.items, key=lambda i: i["id"], reverse=True)
        if filters.get("review_status"):
            rows = [i for i in rows if i["review_status"] == filters["review_status"]]
        if filters.get("after") is not None:
            rows = [i for i in rows if i["id"] < filters["after"]]
        return _page(rows[: filters["limit"] + 1], filters["limit"], lambda r: r["id"])

    def find_accounts(self, *, status=None, platform=None, source=None, after=None, limit=50):
        rows = [a for a in self.accounts if (status is None or a["status"] == status) and (after is None or a["id"] > after)]
        return _page(rows[: limit + 1], limit, lambda r: r["id"])

    def get_account(self, account_id):
        a = next((a for a in self.accounts if a["id"] == account_id), None)
        if a is None:
            return None
        checks = [{"checked_at": NOW, "status": "ok", "new_posts": 2, "relevant_posts": 1, "digest_items": 1}]
        return {**a, "checks": checks, "items": [i for i in self.items if i["account_id"] == account_id],
                "proposals": [p for p in self.proposals if p["account_id"] == account_id]}

    def find_proposals(self, *, status="pending", kind=None, after=None, limit=50):
        self.calls.append(("find_proposals", status, kind))
        rows = [p for p in self.proposals if (kind is None or p["kind"] == kind) and (after is None or p["id"] > after)]
        return _page(rows[: limit + 1], limit, lambda r: r["id"])

    def get_proposal(self, proposal_id):
        return next((p for p in self.proposals if p["id"] == proposal_id), None)

    def get_items(self, ids):
        return [i for i in self.items if i["id"] in ids]

    def find_account(self, account_id):
        return next((a for a in self.accounts if a["id"] == account_id), None)

    # writes, with the same rules as PostgresAccountStore

    def set_review_status(self, ids, status):
        self.calls.append(("set_review_status", ids, status))
        updated = []
        for i in self.items:
            if i["id"] in ids:
                i["reviewed_at"] = None if status == "pending" else i["reviewed_at"] if i["review_status"] == status else NOW
                i["review_status"] = status
                updated.append(i["id"])
        return sorted(updated)

    def decide(self, proposal_id, accept):
        p = self.get_proposal(proposal_id)
        if p is None or p["status"] != "pending":
            return None
        p.update(status="accepted" if accept else "dismissed", decided_at=NOW)
        new_status = DECISIONS[(p["kind"], accept)]
        if new_status:
            p["account_status"] = new_status
        return {**p, "account_status": new_status}

    def add_account(self, platform, url, *, name=None, note=None):
        url = platforms.account_url(platform, url)  # the real rule: ValueError for an unknown platform or a non-account
        existing = next((a for a in self.accounts if a["url"] == url), None)
        if existing:
            return existing["id"], False
        new = account(max(a["id"] for a in self.accounts) + 1, platform=platform, url=url, name=name, note=note)
        self.accounts.append(new)
        return new["id"], True

    def update_account(self, account_id, *, status=None, name=None, note=None):
        a = self.find_account(account_id)
        if a is None:
            return None
        if status is not None and status != a["status"] and a["pending_proposal"]:
            raise PendingProposalError(a["pending_proposal"]["id"], a["pending_proposal"]["kind"])
        if status is not None:
            a["status"] = status
        for field, value in (("name", name), ("note", note)):
            if value is not None:
                a[field] = value or None
        return a


@pytest.fixture
def store():
    return FakeApiStore()


@pytest.fixture
def api(store):
    return TestClient(create_app(store=store, tokens=TOKENS))


def get(api, path, token=RO, **params):
    return api.get(path, params=params, headers={"Authorization": f"Bearer {token}"} if token else {})


# ---------------------------------------------------------------- auth, health, errors


def test_auth_is_required_except_for_health(api):
    assert api.get("/healthz").json()["status"] == "ok"
    assert get(api, "/v1/summary", token=None).status_code == 401
    assert get(api, "/v1/summary", token="wrong-token-0123456789").status_code == 401
    assert api.get("/v1/summary", headers={"Authorization": f"Basic {RO}"}).status_code == 401
    assert get(api, "/v1/summary").status_code == 200
    assert get(api, "/v1/summary", token=RW).status_code == 200


def test_docs_and_schema_are_served(api):
    assert api.get("/docs").status_code == 200
    schema = api.get("/openapi.json").json()
    assert "/v1/items" in schema["paths"] and "/healthz" not in schema["paths"]
    assert get(api, "/v1/items", token=None).status_code == 401, "the docs don't open the data"


def test_database_outage_is_503(api, store):
    def down():
        raise psycopg.OperationalError("connection refused")

    store.summary = down
    r = get(api, "/v1/summary")
    assert r.status_code == 503 and r.json() == {"detail": "database unavailable"}


def test_startup_refuses_without_tokens_or_database(monkeypatch, store):
    monkeypatch.setattr(config, "HARCERZ_API_TOKENS", "")
    with pytest.raises(RuntimeError, match="HARCERZ_API_TOKENS"), TestClient(create_app(store=store)):
        pass
    with pytest.raises(RuntimeError, match="HARCERZ_API_DB_URL nor SUPABASE_DB_URL"), TestClient(create_app(tokens=TOKENS)):
        pass
    monkeypatch.setattr(config, "HARCERZ_API_TOKENS", f"dbs-strona:rw:{RW}")
    with TestClient(create_app(store=store)) as client:
        assert get(client, "/v1/summary", token=RW).status_code == 200


def test_parse_tokens():
    assert parse_tokens(f" dbs-strona:rw:{RW} , agent:ro:{RO},") == {RW: Client("dbs-strona", "rw"), RO: Client("agent", "ro")}
    assert parse_tokens("") == {}
    for bad in (f"dbs-strona:admin:{RW}", f"dbs-strona:{RW}", "dbs-strona:rw:short", f"a:rw:{RW},b:ro:{RW}", f":rw:{RW}"):
        with pytest.raises(ValueError):
            parse_tokens(bad)


def test_cursor_round_trip_and_garbage(api):
    assert decode_cursor(encode_cursor(date(2026, 11, 30)), date.fromisoformat) == date(2026, 11, 30)
    assert decode_cursor(encode_cursor(["2026-11-30T08:00:00+00:00", 5]), list) == ["2026-11-30T08:00:00+00:00", 5]
    assert encode_cursor(None) is None
    for bad in ("not-base64!", encode_cursor("x"), encode_cursor(1.5)):
        assert get(api, "/v1/items", cursor=bad).status_code == 422
    assert get(api, "/v1/items", reviewed_since="2026-11-01T00:00:00Z", cursor=encode_cursor(5)).status_code == 422


# ---------------------------------------------------------------- reads


def test_summary(api):
    body = get(api, "/v1/summary").json()
    assert body["pending_items"] == 3 and body["pending_proposals"] == {"add": 1, "remove": 1}
    assert body["review_window_days"] == 28 and body["pending_since"] == "2026-11-02"
    assert body["latest_digest"]["digest_date"] == "2026-11-30"


def test_digests_page_through_with_cursor(api, store):
    first = get(api, "/v1/digests", limit=1).json()
    assert [d["id"] for d in first["data"]] == [1]
    assert first["data"][0]["counts"] == {"pending": 3, "selected": 1, "rejected": 0}
    second = get(api, "/v1/digests", limit=1, cursor=first["next_cursor"]).json()
    assert [d["id"] for d in second["data"]] == [2] and second["next_cursor"] is None
    assert store.calls[-1] == ("list_digests", 1, date(2026, 11, 30))


def test_digest_detail_groups_items_by_story(api):
    body = get(api, "/v1/digests/1").json()
    assert [(s["title"], [i["id"] for i in s["items"]]) for s in body["stories"]] == [("B", [2]), ("A", [3, 1]), (None, [4])]
    assert body["stories"][0]["is_follow_up"] is True and "urls" not in body["stories"][0]
    assert body["counts"] == {"pending": 3, "selected": 1, "rejected": 0}
    assert body["ideas"][0]["angle"] == "Kąt"
    assert get(api, "/v1/digests/by-date/2026-11-29").json()["id"] == 2
    assert get(api, "/v1/digests/99").status_code == 404
    assert get(api, "/v1/digests/by-date/2000-01-01").status_code == 404
    assert get(api, "/v1/digests/by-date/yesterday").status_code == 422


def test_items_filters_and_pagination(api, store):
    body = get(api, "/v1/items", review_status="selected").json()
    assert [i["id"] for i in body["data"]] == [2] and body["data"][0]["reviewed_at"] is not None
    page1 = get(api, "/v1/items", limit=2).json()
    page2 = get(api, "/v1/items", limit=2, cursor=page1["next_cursor"]).json()
    assert [i["id"] for i in page1["data"] + page2["data"]] == [5, 4, 3, 2]
    get(api, "/v1/items", min_relevance=9, since="2026-11-01", reviewed_since="2026-11-30T07:00:00Z", category="research")
    filters = store.calls[-1][1]
    assert filters["min_relevance"] == 9 and filters["since"] == date(2026, 11, 1) and filters["category"] == "research"
    assert filters["reviewed_since"] == datetime(2026, 11, 30, 7, tzinfo=UTC)
    assert get(api, "/v1/items", review_status="approved").status_code == 422
    assert get(api, "/v1/items", min_relevance=11).status_code == 422
    assert get(api, "/v1/items", limit=500).status_code == 422


def test_accounts_list_and_detail(api):
    body = get(api, "/v1/accounts", status="paused").json()
    assert [a["id"] for a in body["data"]] == [2]
    assert body["data"][0]["pending_proposal"] == {"id": 7, "kind": "remove"}
    assert body["data"][0]["performance"]["ok_rate"] == 0.75
    assert get(api, "/v1/accounts", status="unknown").status_code == 422

    detail = get(api, "/v1/accounts/2").json()
    assert detail["checks"][0]["status"] == "ok" and detail["items"] == []
    assert detail["proposals"][0]["outcome"] == {"accept": "removed", "dismiss": None}
    assert detail["proposals"][0]["account"]["url"] == "https://facebook.com/acc-2"
    assert get(api, "/v1/accounts/99").status_code == 404


def test_proposals_carry_account_and_outcome(api, store):
    body = get(api, "/v1/proposals").json()
    add = next(p for p in body["data"] if p["kind"] == "add")
    assert add["outcome"] == {"accept": "active", "dismiss": "rejected"}
    assert add["account"] == {"id": 3, "platform": "facebook", "url": "https://facebook.com/acc-3", "name": "Konto 3",
                              "status": "candidate"}
    assert store.calls[-1] == ("find_proposals", "pending", None)
    get(api, "/v1/proposals", status="all", kind="add")
    assert store.calls[-1] == ("find_proposals", None, "add")
    assert get(api, "/v1/proposals", kind="maybe").status_code == 422


def test_actor_is_logged_not_required(api, caplog):
    caplog.set_level("INFO", logger="harcerz_zwiadowca.api")
    api.get("/v1/summary", headers={"Authorization": f"Bearer {RW}", "X-Actor": "redaktor@example.org"})
    assert any("client=dbs-strona actor=redaktor@example.org" in r.getMessage() for r in caplog.records)
    assert not any(RW in r.getMessage() for r in caplog.records), "tokens never reach the log"



# ---------------------------------------------------------------- writes


def send(api, method, path, body, token=RW):
    return api.request(method, path, json=body, headers={"Authorization": f"Bearer {token}"})


def test_writes_need_an_rw_token(api, store):
    writes = [("PATCH", "/v1/items/1", {"review_status": "selected"}),
              ("POST", "/v1/items/review", {"ids": [1], "review_status": "selected"}),
              ("POST", "/v1/proposals/7/decision", {"accept": True}), ("POST", "/v1/accounts", {"url": "https://facebook.com/x"}),
              ("PATCH", "/v1/accounts/1", {"name": "X"})]
    for method, path, body in writes:
        assert send(api, method, path, body, token=RO).status_code == 403, path
        assert send(api, method, path, body, token=None).status_code == 401, path
    assert not any(c[0] == "set_review_status" for c in store.calls)
    assert store.items[0]["review_status"] == "pending"


def test_review_item_sets_and_reverts(api, store):
    r = send(api, "PATCH", "/v1/items/1", {"review_status": "selected"})
    assert r.status_code == 200 and r.json()["review_status"] == "selected" and r.json()["reviewed_at"]
    r = send(api, "PATCH", "/v1/items/1", {"review_status": "pending"})
    assert r.json()["review_status"] == "pending" and r.json()["reviewed_at"] is None
    assert send(api, "PATCH", "/v1/items/99", {"review_status": "selected"}).status_code == 404
    assert send(api, "PATCH", "/v1/items/1", {"review_status": "maybe"}).status_code == 422


def test_bulk_review_reports_missing(api, store):
    r = send(api, "POST", "/v1/items/review", {"ids": [3, 1, 99, 1], "review_status": "rejected"})
    assert r.status_code == 200 and r.json() == {"updated": [1, 3], "missing": [99]}
    assert store.calls[-1] == ("set_review_status", [1, 3, 99], "rejected")
    assert send(api, "POST", "/v1/items/review", {"ids": [], "review_status": "rejected"}).status_code == 422
    assert send(api, "POST", "/v1/items/review", {"ids": list(range(201)), "review_status": "rejected"}).status_code == 422


def test_proposal_decision(api, store):
    r = send(api, "POST", "/v1/proposals/8/decision", {"accept": True})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "accepted" and body["decided_at"] and body["account"]["status"] == DECISIONS[("add", True)]
    r = send(api, "POST", "/v1/proposals/8/decision", {"accept": False})
    assert r.status_code == 409 and "accepted" in r.json()["detail"]
    assert send(api, "POST", "/v1/proposals/99/decision", {"accept": True}).status_code == 404
    assert send(api, "POST", "/v1/proposals/7/decision", {}).status_code == 422


def test_add_account(api, store):
    r = send(api, "POST", "/v1/accounts", {"url": "https://facebook.com/nowe", "name": "Nowe", "note": ""})
    assert r.status_code == 201
    assert r.json()["url"] == "https://facebook.com/nowe" and r.json()["status"] == "active" and r.json()["note"] is None
    r = send(api, "POST", "/v1/accounts", {"url": "https://facebook.com/acc-1"})
    assert r.status_code == 409 and r.json()["account"]["id"] == 1 and r.json()["detail"]
    assert send(api, "POST", "/v1/accounts", {"url": "not a url"}).status_code == 422
    assert send(api, "POST", "/v1/accounts", {"platform": "tiktok", "url": "https://tiktok.com/@x"}).status_code == 422
    assert send(api, "POST", "/v1/accounts", {"url": ""}).status_code == 422


def test_add_account_takes_the_platform_from_the_url(api, store):
    r = send(api, "POST", "/v1/accounts", {"url": "https://www.example.org/blog/post-1", "name": "Blog"})
    assert r.status_code == 201 and r.json()["platform"] == "web" and r.json()["url"] == "https://example.org/"
    r = send(api, "POST", "/v1/accounts", {"url": "https://www.facebook.com/FundacjaX/posts/pfbid1"})
    assert r.status_code == 201 and r.json()["platform"] == "facebook" and r.json()["url"] == "https://facebook.com/FundacjaX"
    r = send(api, "POST", "/v1/accounts", {"platform": "web", "url": "https://www.facebook.com/FundacjaY"})
    assert r.status_code == 422, "an explicit platform is not overridden"
    r = send(api, "POST", "/v1/accounts", {"url": "https://pubmed.ncbi.nlm.nih.gov/?term=smartphone+sleep&sort=date"})
    assert r.status_code == 201 and r.json()["platform"] == "research"
    assert r.json()["url"] == "https://pubmed.ncbi.nlm.nih.gov/?term=smartphone+sleep"
    r = send(api, "POST", "/v1/accounts", {"url": "https://wiadomosci.onet.pl/kraj/x"})
    assert r.status_code == 422 and "not a web account" in r.json()["detail"]


def test_edit_account(api, store):
    r = send(api, "PATCH", "/v1/accounts/1", {"status": "removed", "note": "Nieaktywne"})
    assert r.status_code == 200 and r.json()["status"] == "removed" and r.json()["note"] == "Nieaktywne"
    r = send(api, "PATCH", "/v1/accounts/1", {"status": "active", "note": ""})
    assert r.json()["status"] == "active" and r.json()["note"] is None and r.json()["name"] == "Konto 1"
    r = send(api, "PATCH", "/v1/accounts/2", {"status": "active"})
    assert r.status_code == 409 and r.json()["proposal"] == {"id": 7, "kind": "remove"}
    assert send(api, "PATCH", "/v1/accounts/2", {"name": "Nowa nazwa"}).status_code == 200, "name edits are fine"
    assert send(api, "PATCH", "/v1/accounts/1", {"status": "rejected"}).status_code == 422, "not a manual status"
    assert send(api, "PATCH", "/v1/accounts/99", {"name": "X"}).status_code == 404
