"""Account review tests: clean-up rules and the review graph with a fake store, reader, triager and search."""

from datetime import date, datetime

from harcerz_zwiadowca.memory import Memory
from harcerz_zwiadowca.models import AccountPage, Post, SiteProfile
from harcerz_zwiadowca.reader import ReadResult
from harcerz_zwiadowca.review import (
    ReviewSettings,
    known_accounts,
    removal_proposals,
    run_review,
)

TODAY = date(2026, 11, 30)
S = ReviewSettings(window_days=28, min_checks=3, min_reviewed=2, max_failures=3, max_candidates=5, min_relevance=8)


def acc(id, url=None, status="active", **kw):
    return {"id": id, "platform": "facebook", "url": url or f"https://facebook.com/acc-{id}", "name": f"Acc {id}",
            "status": status, **kw}


def check(account_id, day, status="ok", new=1, relevant=0, digest=0):
    return {"account_id": account_id, "checked_at": datetime(2026, 11, day, 8), "status": status,
            "new_posts": new, "relevant_posts": relevant, "digest_items": digest}


def perf(**kw):
    base = {"checks": 5, "ok_checks": 5, "failed_in_a_row": 0, "new_posts": 5, "relevant_posts": 2,
            "digest_items": 2, "selected": 1, "rejected": 0}
    return {**base, **kw}


def test_removal_proposals_skip_snoozed_paused_and_agent_wide_failures():
    accounts = [acc(1), acc(2), acc(3), acc(4, status="paused"), acc(5)]
    perfs = {1: perf(relevant_posts=0), 2: perf(relevant_posts=0), 3: perf(relevant_posts=0),
             4: perf(relevant_posts=0), 5: perf()}
    proposals = [
        {"account_id": 2, "kind": "remove", "status": "pending", "decided_at": None},
        {"account_id": 3, "kind": "remove", "status": "dismissed", "decided_at": datetime(2026, 11, 20)},
    ]
    result = removal_proposals(accounts, perfs, proposals, S, TODAY)
    assert [(r["account_id"], r["reason"]) for r in result] == [(1, "no_relevant_posts")]
    assert result[0]["evidence"]["window_days"] == 28

    # an old dismissal no longer protects the account
    proposals[1]["decided_at"] = datetime(2026, 10, 1)
    assert [r["account_id"] for r in removal_proposals(accounts, perfs, proposals, S, TODAY)] == [1, 3]

    # everyone failing = the agent's problem (logged out?), nobody is proposed for failing
    failing = {i: perf(failed_in_a_row=4) for i in perfs}
    assert removal_proposals(accounts, failing, [], S, TODAY) == []
    some_failing = {**{i: perf() for i in perfs}, 1: perf(failed_in_a_row=4)}
    assert [r["reason"] for r in removal_proposals(accounts, some_failing, [], S, TODAY)] == ["failing"]


def test_known_accounts_let_old_screened_out_back_in():
    accounts = [acc(1, "https://facebook.com/Active"),
                acc(2, "https://facebook.com/recent", "screened_out", discovery={"checked_on": "2026-11-01"}),
                acc(3, "https://facebook.com/old", "screened_out", discovery={"checked_on": "2026-06-01"}),
                acc(4, "https://facebook.com/rejected", "rejected")]
    assert known_accounts(accounts, S, TODAY) == {
        "https://facebook.com/active", "https://facebook.com/recent", "https://facebook.com/rejected"}


# ---------------------------------------------------------------- the graph


class FakeStore:
    def __init__(self, accounts, checks=(), reviewed=(), proposals=()):
        self.accounts = list(accounts)
        self.checks = list(checks)
        self.reviewed = list(reviewed)
        self._proposals = list(proposals)
        self.saved = []

    def list_accounts(self):
        return self.accounts

    def checks_since(self, since):
        return [c for c in self.checks if c["checked_at"].date() >= since]

    def reviewed_items_since(self, since):
        return self.reviewed

    def proposals(self, status=None):
        return self._proposals

    def save_review(self, removals, candidates, screened_out):
        self.saved.append({"removals": removals, "candidates": candidates, "screened_out": screened_out})
        return {"remove_proposals": len(removals), "add_proposals": len(candidates), "screened_out": len(screened_out)}


GOOD = "https://facebook.com/good-fund"
WEAK = "https://facebook.com/weak-fund"
BROKEN = "https://facebook.com/broken-page"
LINKED_SITE = "https://badania.example.edu/raport"  # a link in a relevant post: a web lead for its site
SITE = "https://badania.example.edu/"


def fake_reader(url, memory=None, platform="facebook"):
    if url == BROKEN:
        raise RuntimeError("browser crashed")
    if platform == "web":
        text = "kiermasz ciast" if "nudny" in url else "smartfony w szkołach: nowy raport"
    else:
        text = "smartfony a sen dzieci" if url == GOOD else "kiermasz ciast"
    return ReadResult(page=AccountPage(posts=[Post(url=f"{url}/posts/1", text=text)]), stats={})


def fake_triager(items):
    return [{**it, "relevance": 9 if "smartfon" in it["text"] else 2, "relevance_reason": "r"} for it in items]


def site_checker(kind="research", name="Instytut Badań"):
    calls = []

    def check(url, posts):
        calls.append(url)
        return SiteProfile(name=name, kind=kind, language="pl", topics="children and screens", regular=True, reason="r")

    check.calls = calls
    return check


def review(tmp_path, store, linked_site=False, **kw):
    memory_path = tmp_path / "memory.db"
    with Memory(memory_path) as m:  # the daily run remembered these mentions in relevant posts
        m.remember_mentions("2026-11-25", [
            {"item_key": "https://facebook.com/acc-1/posts/7", "platform": "facebook", "relevance": 9,
             "account_url": "https://facebook.com/acc-1",
             "mentioned_accounts": [{"name": "Good", "url": GOOD}, {"name": "Acc 2", "url": "https://facebook.com/acc-2"}],
             "external_link": LINKED_SITE if linked_site else None},
        ])
    defaults = {"store": store, "memory_path": memory_path, "reader": fake_reader, "triager": fake_triager,
                "site_checker": site_checker(), "today": TODAY}
    return run_review(**{**defaults, **kw})


def test_review_proposes_removals_and_candidates(tmp_path, monkeypatch):
    import harcerz_zwiadowca.review as review_module

    monkeypatch.setattr(review_module, "ReviewSettings", lambda: S)
    accounts = [acc(1), acc(2)]
    checks = [check(1, d, relevant=1, digest=1) for d in (20, 21, 22)] + [check(2, d) for d in (20, 21, 22)]
    store = FakeStore(accounts, checks)

    queries_seen = []

    def search(q):
        queries_seen.append(q)
        return [{"title": "Weak | Facebook", "link": WEAK}, {"title": "Broken", "link": BROKEN}]

    stats = review(tmp_path, store, search=search, query_writer=lambda names, titles, platform: ["cyfrowe dzieciństwo"])

    assert [(r["account_id"], r["reason"]) for r in stats["removals"]] == [(2, "no_relevant_posts")]
    # one query per searchable platform; the Facebook links found by the web query aren't web sites
    assert queries_seen == ["cyfrowe dzieciństwo site:facebook.com", "cyfrowe dzieciństwo"]
    assert stats["search_queries"] == ["facebook: cyfrowe dzieciństwo", "web: cyfrowe dzieciństwo"]
    verdicts = {c["url"]: c["verdict"] for c in stats["candidates"]}
    assert verdicts == {GOOD: "candidate", WEAK: "screened_out", BROKEN: "unreachable"}  # acc-2 is known
    assert len(stats["errors"]) == 1 and "browser crashed" in stats["errors"][0]

    (saved,) = store.saved
    (cand,) = saved["candidates"]
    assert cand["url"] == GOOD and cand["name"] == "Good"
    assert cand["discovery"]["found_via"]["mentions"] == 1 and cand["discovery"]["check"]["relevant_posts"] == 1
    assert cand["discovery"]["checked_on"] == "2026-11-30"
    assert [c["url"] for c in saved["screened_out"]] == [WEAK]
    assert stats["saved"] == {"remove_proposals": 1, "add_proposals": 1, "screened_out": 1}


def test_review_without_search_uses_mentions_only(tmp_path):
    stats = review(tmp_path, FakeStore([acc(1), acc(2)]))
    assert stats["search_queries"] == []
    assert [c["url"] for c in stats["candidates"]] == [GOOD]


def test_dry_run_and_switches(tmp_path):
    store = FakeStore([acc(1), acc(2)])
    stats = review(tmp_path, store, dry_run=True, cleanup=False)
    assert store.saved == [] and stats["saved"] == {} and stats["removals"] == []
    assert stats["candidates"]  # discovery still ran

    stats = review(tmp_path, store, discovery=False, dry_run=True)
    assert stats["candidates"] == []


def test_failing_query_writer_does_not_stop_discovery(tmp_path):
    def broken_writer(names, titles, platform):
        raise ValueError("model down")

    stats = review(tmp_path, FakeStore([acc(1), acc(2)]), search=lambda q: [], query_writer=broken_writer)
    assert [e.split(":")[0] for e in stats["errors"]] == ["facebook search queries", "web search queries"]
    assert "model down" in stats["errors"][0]
    assert [c["url"] for c in stats["candidates"]] == [GOOD]


# ---------------------------------------------------------------- websites


def test_a_linked_site_is_checked_and_proposed(tmp_path):
    checker = site_checker(kind="research", name="Instytut Badań")
    store = FakeStore([acc(1), acc(2)])
    stats = review(tmp_path, store, linked_site=True, site_checker=checker)

    assert {c["url"]: c["verdict"] for c in stats["candidates"]} == {GOOD: "candidate", SITE: "candidate"}
    assert checker.calls == [SITE]  # only web candidates get the site check
    assert next(c for c in stats["candidates"] if c["url"] == SITE)["site"] == "research"
    site = next(c for c in store.saved[0]["candidates"] if c["url"] == SITE)
    assert site["platform"] == "web" and site["name"] == "Instytut Badań"  # the name comes from the site check
    assert site["discovery"]["check"]["site"]["kind"] == "research"
    assert site["discovery"]["found_via"]["mentions"] == 1


def test_a_site_of_the_wrong_kind_is_screened_out_without_triage(tmp_path):
    triaged = []

    def triager(items):
        triaged.extend(it["url"] for it in items)
        return fake_triager(items)

    store = FakeStore([acc(1), acc(2)])
    stats = review(tmp_path, store, linked_site=True, triager=triager, site_checker=site_checker(kind="general_news"))
    assert {c["url"]: c["verdict"] for c in stats["candidates"]}[SITE] == "screened_out"
    assert not any(SITE in u for u in triaged)
    out = next(c for c in store.saved[0]["screened_out"] if c["url"] == SITE)
    assert out["discovery"]["check"]["reason"].startswith("site kind: general_news")


def test_web_search_finds_sites_within_their_own_budget(tmp_path, monkeypatch):
    import harcerz_zwiadowca.review as review_module

    settings = ReviewSettings(window_days=28, min_checks=3, min_reviewed=2, max_failures=3, max_candidates=5,
                              max_web_candidates=2, min_relevance=8)
    monkeypatch.setattr(review_module, "ReviewSettings", lambda: settings)

    def search(q):
        if q.endswith("site:facebook.com"):
            return []
        return [
            {"title": "Artykuł o smartfonach", "link": "https://www.blog-a.pl/2026/11/artykul"},
            {"title": "Inny", "link": "https://blog-b.org/post"},
            {"title": "Trzeci", "link": "https://nudny-c.pl/x"},
            {"title": "Portal", "link": "https://wiadomosci.onet.pl/kraj/x"},  # never a site to follow
            {"title": "FB", "link": "https://www.facebook.com/SomePage"},  # Facebook's, not web's
        ]

    def writer(names, titles, platform):
        return ["szkoła bez telefonów"] if platform == "web" else ["q1"]

    stats = review(tmp_path, FakeStore([acc(1), acc(2)]), search=search, query_writer=writer)
    web = [c for c in stats["candidates"] if c["url"] != GOOD]
    assert len(web) == 2  # the web budget, separate from Facebook's
    assert {c["url"] for c in web} <= {"https://blog-a.pl/", "https://blog-b.org/", "https://nudny-c.pl/"}
    assert all(c["name"] == "Instytut Badań" for c in web)  # an article's title is never used as the site's name
